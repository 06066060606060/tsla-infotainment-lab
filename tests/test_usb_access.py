import sys
from pathlib import Path
import pytest
pytest.importorskip('fcntl')
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'infotainment_lab'))
import usb_devices


def test_rule_only_grants_read_to_usb_block_devices():
    rule = usb_devices.storage_access_rule(1000)
    assert 'SUBSYSTEM=="block"' in rule and 'SUBSYSTEMS=="usb"' in rule
    assert 'MODE="0640"' in rule and 'GROUP="1000"' in rule
    assert 'sdg' not in rule


@pytest.mark.parametrize('bad', [0, -1, '1000', '1000"', True])
def test_invalid_group(bad):
    with pytest.raises(ValueError): usb_devices.storage_access_rule(bad)


def test_install_and_symlink_refusal(tmp_path, monkeypatch):
    calls=[]
    monkeypatch.setattr(usb_devices, 'run', lambda args: calls.append(args))
    target=Path(usb_devices.install_storage_access(1000,tmp_path))
    assert target.read_text()==usb_devices.storage_access_rule(1000)
    assert calls==[['udevadm','control','--reload-rules']]
    target.unlink()
    other=tmp_path/'keep';other.write_text('unchanged')
    target.symlink_to(other)
    with pytest.raises(ValueError): usb_devices.install_storage_access(1000,tmp_path)
    assert other.read_text()=='unchanged'
