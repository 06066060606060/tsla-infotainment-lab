"""USB controls send structured paths and remain usable after errors."""
import json
from types import SimpleNamespace
from PySide6.QtWidgets import QApplication
from infotainment_lab.usb_panel import UsbPanel


def test_usb_panel_roundtrip():
    app = QApplication.instance() or QApplication([])
    calls = []
    def call(*args):
        calls.append(args)
        return True
    panel = UsbPanel(SimpleNamespace(bridge=SimpleNamespace(call=call)))
    panel.partition.setText('/dev/sda2')
    panel.request('mount', 'image', '/mnt/c/USB images/example.img')
    args = calls[0]
    assert args[0] == 'usb-storage'
    assert args[args.index('--path') + 1] == '/mnt/c/USB images/example.img'
    assert json.loads(args[args.index('--payload') + 1])['partition'] == '/dev/sda2'
    assert not panel.buttons[0].isEnabled()
    panel.received({'ok': False, 'error': 'Choose a partition'})
    assert panel.buttons[0].isEnabled()
    assert panel.message.text() == 'Choose a partition'
    panel.received({'ok': True, 'data': {'mounted': True, 'mountpoint': '/mnt/media/usb-test', 'source': 'fixture'}})
    assert 'Mounted read-only' in panel.message.text()
    assert 'not verified' in panel.message.text()
    panel.received({'ok': True, 'data': {'mounted': True, 'read_only': False, 'source': '/tmp/USB folder'}})
    assert 'Mounted read-write' in panel.message.text()
    panel.close()
