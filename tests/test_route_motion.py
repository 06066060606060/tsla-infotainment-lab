import json
import pytest
from infotainment_lab.core import atomic_json, load_json
from infotainment_lab.route_motion import RouteMotion, destination, decode_shape
from infotainment_lab.simulation import Simulation


def test_destination_hemispheres_and_invalid():
    assert destination('(43.769920 N, 1.362211 E)') == (43.769920, 1.362211)
    assert destination('(10.5 S, 20.3 W)') == (-10.5, -20.3)
    for value in ('<invalid>', '(999 N, 1 E)', 'nan'):
        with pytest.raises(ValueError): destination(value)
    with pytest.raises(ValueError): decode_shape('_')


def encode(points):
    out, previous = '', [0, 0]
    for point in points:
        for axis, coordinate in enumerate(point):
            value = round(coordinate * 1e5)
            delta = value - previous[axis]
            previous[axis] = value
            number = ~(delta << 1) if delta < 0 else delta << 1
            while number >= 32:
                out += chr(((number & 31) | 32) + 63)
                number >>= 5
            out += chr(number + 63)
    return out


def setup_motion(tmp_path):
    clock = [0.0]
    end = ['Active', '(43.601 N, 1.400 E)', encode([(43.600, 1.400), (43.601, 1.400)])]
    atomic_json(tmp_path / 'controls.json', Simulation().as_dict())
    calls = []
    def navigation():
        calls.append(end.copy())
        return end
    motion = RouteMotion(tmp_path, navigation, lambda: clock[0])
    return motion, clock, end, calls


def test_start_drive_route_speed_arrival_and_disable(tmp_path):
    motion, clock, end, calls = setup_motion(tmp_path)
    start = (43.600, 1.400)
    motion.tick(True, start)
    assert load_json(tmp_path / 'controls.json')['gear'] == 'D'
    for step in range(1, 80):
        clock[0] = step * .5
        motion.tick(True, start)
    assert motion.geometry == end[2]
    assert motion.fix[:2] == (43.601, 1.400)
    assert motion.speed == 0
    assert load_json(tmp_path / 'fsd-motion-status.json')['phase'] == 'arrived'
    motion.tick(False, start)
    assert load_json(tmp_path / 'controls.json')['speed_kph'] == 0


def test_route_change_no_destination_and_manual_override(tmp_path):
    motion, clock, end, calls = setup_motion(tmp_path)
    start = (43.600, 1.400)
    end[0] = 'Inactive'
    motion.tick(True, start)
    assert motion.points is None and motion.speed == 0
    end[0] = 'Active'
    clock[0] = 1
    motion.tick(True, start)
    assert motion.speed > 0
    end[1] = '(43.602 N, 1.400 E)'
    end[2] = encode([(43.600, 1.400), (43.602, 1.400)])
    clock[0] = 7
    motion.tick(True, start)
    assert motion.end == (43.602, 1.400)
    atomic_json(tmp_path / 'controls.json', Simulation(gear='P').as_dict())
    clock[0] = 8
    motion.tick(True, start)
    assert motion.blocked
    assert load_json(tmp_path / 'controls.json')['gear'] == 'P'
    motion.tick(False, start)
    assert load_json(tmp_path / 'controls.json')['gear'] == 'P'


def test_route_failure_never_moves(tmp_path):
    motion, clock, end, calls = setup_motion(tmp_path)
    def broken(*args): raise ValueError('No route')
    motion.read_navigation = broken
    clock[0] = 1
    motion.tick(True, (43.600,1.400))
    assert load_json(tmp_path / 'controls.json')['speed_kph'] == 0
    assert load_json(tmp_path / 'fsd-motion-status.json')['phase'] == 'route-unavailable'

def test_disable_stops_moving_without_resetting_gear(tmp_path):
    motion, clock, end, calls = setup_motion(tmp_path)
    motion.tick(True, (43.600, 1.400))
    clock[0] = 1
    motion.tick(True, (43.600, 1.400))
    assert load_json(tmp_path / 'controls.json')['speed_kph'] > 0
    motion.tick(False, (43.600, 1.400))
    controls = load_json(tmp_path / 'controls.json')
    assert controls['gear'] == 'D' and controls['speed_kph'] == 0



def test_follow_native_bend_and_reroute_same_destination(tmp_path):
    from infotainment_lab.route_motion import project_onto_route
    motion, clock, end, calls = setup_motion(tmp_path)
    points = [(43.600, 1.400), (43.600, 1.401), (43.601, 1.401), (43.601, 1.400)]
    end[2] = encode(points)
    assert decode_shape(end[2]) == points
    motion.tick(True, points[0])
    for step in range(1, 12):
        clock[0] = step * .5
        motion.tick(True, points[0])
        assert project_onto_route(points, motion.fix[:2])[1] < .01
    replacement = [motion.fix[:2], (43.601, 1.4005), (43.601, 1.400)]
    end[2] = encode(replacement)
    clock[0] = 8
    motion.tick(True, points[0])
    assert motion.geometry == end[2]
    assert project_onto_route(decode_shape(end[2]), motion.fix[:2])[1] < .01


def test_missing_or_remote_native_route_never_uses_a_fallback(tmp_path):
    motion, clock, end, calls = setup_motion(tmp_path)
    end[2] = ''
    motion.tick(True, (43.600, 1.400))
    assert motion.speed == 0 and motion.fix is None
    end[2] = encode([(44,2),(43.601,1.400)])
    clock[0] = 6
    motion.tick(True, (42,1))
    assert motion.speed == 0 and motion.fix is None
