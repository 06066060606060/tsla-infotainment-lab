"""Destination-based desktop motion; no vehicle controller or CAN transport."""
import json
import math
import re
import time
from pathlib import Path

try:
    from .core import atomic_json, load_json
    from .simulation import Simulation, STEERING_RATIO, WHEELBASE_M
    from .replay import controls_lock
    from .gps_feed import distance_m, point_at
except ImportError:  # staged Linux worker
    from core import atomic_json, load_json
    from simulation import Simulation, STEERING_RATIO, WHEELBASE_M
    from replay import controls_lock
    from gps_feed import distance_m, point_at


def destination(value):
    match = re.fullmatch(r'\(\s*([\d.]+)\s*([NS]),\s*([\d.]+)\s*([EW])\s*\)', str(value))
    if not match:
        raise ValueError('Navigation destination is unavailable.')
    lat, ns, lon, ew = match.groups()
    point = (float(lat) * (-1 if ns == 'S' else 1), float(lon) * (-1 if ew == 'W' else 1))
    if not (-90 <= point[0] <= 90 and -180 <= point[1] <= 180):
        raise ValueError('Invalid navigation coordinates.')
    return point


def decode_shape(encoded):
    """Decode the native Google route polyline (1e-5 degree precision)."""
    result, point, index = [], [0, 0], 0
    while index < len(encoded):
        for axis in range(2):
            value = shift = 0
            while True:
                if index >= len(encoded) or shift > 30:
                    raise ValueError('Invalid route geometry.')
                byte = ord(encoded[index]) - 63
                index += 1
                if not 0 <= byte <= 63:
                    raise ValueError('Invalid route geometry.')
                value |= (byte & 31) << shift
                shift += 5
                if byte < 32:
                    break
            point[axis] += ~(value >> 1) if value & 1 else value >> 1
        lat, lon = point[0] / 1e5, point[1] / 1e5
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError('Invalid route coordinates.')
        result.append((lat, lon))
    if len(result) < 2:
        raise ValueError('Route has no usable geometry.')
    return result


def project_onto_route(points, position):
    """Distance along the nearest segment and its separation from the GPS fix."""
    traversed, best = 0.0, (float('inf'), 0.0)
    scale = math.cos(math.radians(position[0]))
    for a, b in zip(points, points[1:]):
        ax, ay = (a[1] - position[1]) * scale, a[0] - position[0]
        dx, dy = (b[1] - a[1]) * scale, b[0] - a[0]
        denominator = dx * dx + dy * dy
        t = max(0, min(1, -(ax * dx + ay * dy) / denominator)) if denominator else 0
        projected = (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))
        separation, length = distance_m(position, projected), distance_m(a, b)
        if separation < best[0]:
            best = separation, traversed + t * length
        traversed += length
    return best[1], best[0]


class RouteMotion:
    """Own simulator controls only until manual takeover, replay, stop or arrival."""
    def __init__(self, state, read_navigation, clock=time.monotonic):
        self.state, self.read_navigation, self.clock = Path(state), read_navigation, clock
        self.geometry = None
        self.engaged = False
        self.blocked = False
        self.last_controls = None
        self.points = None
        self.end = None
        self.distance = self.speed = 0.0
        self.previous = clock()
        self.retry_at = 0.0
        self.fix = None

    def write_controls(self, speed):
        with controls_lock(self.state):
            current = load_json(self.state / 'controls.json', {})
            replay = load_json(self.state / 'replay-status.json', {}) or {}
            request = load_json(self.state / 'replay-request.json', {}) or {}
            if (replay.get('phase') == 'playing' and time.time() - replay.get('updated_at', 0) < 2
                    and request.get('action') != 'manual'):
                self.blocked = True
                return False
            if self.last_controls is not None and current != self.last_controls:
                self.blocked = True
                return False
            current.update(gear='D', car_off=False, speed_kph=speed * 3.6, brake_pct=0,
                           throttle_pct=0, steering_deg=self.steering if speed else 0)
            self.last_controls = Simulation.parse(current).as_dict()
            atomic_json(self.state / 'controls.json', self.last_controls)
        return True

    def status(self, phase, **extra):
        atomic_json(self.state / 'fsd-motion-status.json', dict(phase=phase,
            updated_at=time.time(), speed_kph=self.speed * 3.6, destination=self.end, route_source='NAV_googlePolyline', **extra))

    def tick(self, requested, position):
        now = self.clock()
        dt, self.previous = min(1.0, max(0, now - self.previous)), now
        self.steering = 0.0
        if not requested:
            if self.engaged and not self.blocked:
                self.write_controls(0)
            self.engaged, self.blocked, self.last_controls = False, False, None
            self.points = self.end = None
            self.speed = self.distance = 0.0
            self.status('idle')
            return self.fix
        controls = load_json(self.state / 'controls.json', {})
        if controls.get('brake_pct', 0) > 0:
            self.blocked = True
            self.speed = 0
            self.status('brake-disengagement')
            return self.fix
        if not self.engaged:
            self.engaged = True
            self.retry_at = 0
            self.write_controls(0)
        if self.blocked:
            self.speed = 0
            self.status('manual-takeover')
            return self.fix
        try:
            active, value, geometry = self.read_navigation()
            if active != 'Active':
                self.points = self.end = None
                self.speed = 0
                self.write_controls(0)
                self.status('waiting-for-destination')
                return self.fix
            end = destination(value)
            if end != self.end or geometry != self.geometry or not self.points:
                self.speed = 0
                self.write_controls(0)
                if now < self.retry_at:
                    return self.fix
                self.retry_at = now + 5
                start = self.fix[:2] if self.fix else position
                if start is None:
                    raise ValueError('No simulated GPS fix.')
                points = decode_shape(geometry)
                along, separation = project_onto_route(points, start)
                if separation > 100 or distance_m(end, points[-1]) > 500:
                    raise ValueError('Waiting for the native route to match the current GPS position/destination.')
                self.points, self.end, self.distance = points, end, along
                self.geometry = geometry
                self.total = sum(distance_m(a, b) for a, b in zip(points, points[1:]))
            remaining = max(0, self.total - self.distance)
            self.speed = min(40 / 3.6, self.speed + 2 * dt, math.sqrt(2 * 2 * remaining))
            advance = min(remaining, self.speed * dt)
            old = point_at(self.points, self.distance)
            self.distance += advance
            self.fix = point_at(self.points, self.distance)
            angle = (self.fix[2] - old[2] + 180) % 360 - 180
            if advance > .1:
                self.steering = max(-540, min(540, -math.degrees(math.atan(
                    WHEELBASE_M * math.radians(angle) / advance)) * STEERING_RATIO))
            if self.total - self.distance < .1:
                self.speed = 0
            if not self.write_controls(self.speed):
                self.speed = 0
                self.status('manual-takeover')
            else:
                self.status('arrived' if self.speed == 0 else 'following-route',
                            distance_m=self.distance, total_m=self.total)
        except Exception as exc:
            self.speed = 0
            self.write_controls(0)
            self.status('route-unavailable', error=str(exc))
        return self.fix