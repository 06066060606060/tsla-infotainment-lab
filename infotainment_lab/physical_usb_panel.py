"""Whole USB device handoff and read-only physical volume mounts."""
import json
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QComboBox


class PhysicalUsbPanel(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        layout = QVBoxLayout(self)
        title = QLabel('Physical USB device — full access')
        title.setObjectName('subtitle')
        layout.addWidget(title)
        hint = QLabel('Transfer a selected USB device from Windows to WSL, including its USB identity and raw sectors. '
                      'Close files using this device first. Windows cannot use it while attached. '
                      'Compatibility share replaces the selected device driver until Stop sharing. '
                      'Full-device access is not read-only; it does not automatically run Tesla USB startup scripts.')
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.devices = QComboBox()
        self.devices.setAccessibleName('Physical USB devices')
        self.devices.setMinimumContentsLength(25)
        self.devices.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        layout.addWidget(self.devices)
        row = QHBoxLayout()
        self.buttons = []
        for title, operation in [('Refresh USB', 'list'), ('Share (admin)', 'share'),
                                 ('Compatibility share (admin)', 'force-share'), ('Attach to WSL', 'attach'), ('Detach to Windows', 'detach'),
                                 ('Stop sharing (admin)', 'unshare')]:
            button = QPushButton(title)
            button.clicked.connect(lambda checked=False, op=operation: self.request(op))
            row.addWidget(button)
            self.buttons.append(button)
        layout.addLayout(row)
        self.volumes = QComboBox()
        self.volumes.setAccessibleName('Linux USB storage devices')
        layout.addWidget(self.volumes)
        self.mount_button = QPushButton('Mount selected USB storage (read-only)')
        self.mount_button.clicked.connect(self.mount_storage)
        layout.addWidget(self.mount_button)
        self.message = QLabel('Refresh to list devices. Windows USB handoff requires usbipd-win 5 or newer.')
        self.message.setWordWrap(True)
        layout.addWidget(self.message)

    def mount_storage(self):
        path = self.volumes.currentData()
        if not path:
            self.message.setText('Refresh USB after attaching the device to WSL.')
            return
        self.window.usb_panel.request('mount', 'physical', path)

    def request(self, operation):
        device = self.devices.currentData() or {}
        if operation != 'list' and not device:
            self.message.setText('Refresh and select a physical USB device first.')
            return
        payload = {'operation': operation, 'busid': device.get('busid'), 'key': device.get('key')}
        if self.window.bridge.call('usb-devices', '--payload', json.dumps(payload)):
            for button in self.buttons:
                button.setEnabled(False)
            self.message.setText('Waiting for Windows administrator approval…' if operation in ('share', 'force-share', 'unshare') else 'Checking USB device state…')

    def received(self, result):
        for button in self.buttons:
            button.setEnabled(True)
        if not result.get('ok'):
            self.message.setText(str(result.get('error', result)))
            return
        data = result.get('data', {})
        selected = (self.devices.currentData() or {}).get('key')
        self.devices.clear()
        for device in data.get('devices', []):
            state = 'Attached' if device['attached'] else 'Compatibility shared' if device.get('forced') else 'Shared' if device['shared'] else 'Not shared'
            self.devices.addItem(f"{device['busid']} · {device['vid_pid']} · {device['description']} · {state}", device)
            if device['key'] == selected:
                self.devices.setCurrentIndex(self.devices.count() - 1)
        lines = []
        if not data.get('wsl'):
            lines.append('Native Linux: USB devices are already handled by the host kernel. Windows handoff controls are unavailable.')
        elif not data.get('installed'):
            lines.append('Install usbipd-win on Windows: winget install --interactive --exact dorssel.usbipd-win')
        else:
            lines.append(f"{len(data.get('devices', []))} Windows USB device(s). Select your device, Share, then Attach.")
        selected_volume = self.volumes.currentData()
        self.volumes.clear()
        for device in data.get('linux_devices', []):
            for block in device['blocks']:
                self.volumes.addItem(f"{block['path']} · {device['description']}", block['path'])
                if block['path'] == selected_volume:
                    self.volumes.setCurrentIndex(self.volumes.count() - 1)
            blocks = ', '.join(b['path'] + (' (readable)' if b['readable'] else ' (permission required)') for b in device['blocks'])
            lines.append(f"Linux sees {device['vid_pid']} · {device['description']} · {blocks or 'no block device'}")
        if not data.get('linux_devices'):
            lines.append('No physical USB device detected by the Linux kernel yet.')
        self.message.setText('\n'.join(lines))
