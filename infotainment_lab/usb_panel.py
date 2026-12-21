"""Native USB storage controls."""
import json
from .physical_usb_panel import PhysicalUsbPanel
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QLineEdit, QFileDialog


class UsbPanel(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        layout = QVBoxLayout(self)
        hint = QLabel('In native sessions, the lab can read and write files in the folder you choose. '
                      'Disk images are mounted read-only. QEMU is not supported. '
                      'UF2 firmware files are not disk images.')
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.partition = QLineEdit()
        self.partition.setPlaceholderText('IMG partition (optional; auto-detected for one filesystem)')
        self.partition.setAccessibleName('Disk image partition')
        layout.addWidget(self.partition)
        row = QHBoxLayout()
        self.buttons = []
        for title, callback in [('Choose folder…', self.folder), ('Choose image…', self.image),
                                ('Eject', lambda: self.request('eject')), ('Refresh', lambda: self.request('status'))]:
            button = QPushButton(title)
            button.clicked.connect(callback)
            row.addWidget(button)
            self.buttons.append(button)
        layout.addLayout(row)
        self.message = QLabel('Choose storage or refresh its mount status. Runtime setup installs the required tools.')
        self.message.setWordWrap(True)
        self.message.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.message)
        self.physical = PhysicalUsbPanel(window)
        layout.addWidget(self.physical)
        layout.addStretch()

    def folder(self):
        path = QFileDialog.getExistingDirectory(self, 'Choose virtual USB folder')
        if path:
            self.request('mount', 'folder', path)

    def image(self):
        path, _ = QFileDialog.getOpenFileName(self, 'Choose disk image', '', 'Disk images (*.img *.iso *.IMG *.ISO)')
        if path:
            self.request('mount', 'image', path)

    def request(self, operation, kind=None, path=None):
        args = ['--payload', json.dumps(dict(operation=operation, kind=kind, partition=self.partition.text() if kind == 'image' else ''))]
        if path:
            args += ['--path', path]
        if self.window.bridge.call('usb-storage', *args):
            self.message.setText('Working…')
            for button in self.buttons:
                button.setEnabled(False)

    def received(self, result):
        for button in self.buttons:
            button.setEnabled(True)
        if not result.get('ok'):
            self.message.setText(str(result.get('error', result)))
            return
        data = result.get('data', {})
        mode = 'read-only' if data.get('read_only', True) else 'read-write'
        text = (f'Mounted {mode}' if data.get('mounted') else 'Ejected') + '\n' + data.get('mountpoint', '')
        if data.get('mounted'):
            text += '\nSource: ' + data.get('source', '') + '\nTesla media: ' + data.get('firmware_detection', 'not verified')
            if data.get('lightshow_path_ready'):
                text += '\nLightShow path available.'
        if data.get('missing_tools'):
            text += '\nRun Runtime setup for: ' + ', '.join(data['missing_tools'])
        self.message.setText(text)
