"""USB mounting boundaries; no firmware, physical disks or root required."""
import os
import sys
from pathlib import Path
import pytest
pytest.importorskip("fcntl", reason="Native USB mounts require Linux")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'infotainment_lab'))
import usb_storage as usb


@pytest.fixture
def storage(tmp_path, monkeypatch):
    media = tmp_path / 'media'
    media.mkdir()
    monkeypatch.setattr(usb, 'MEDIA', media)
    monkeypatch.setattr(usb, 'LIGHTSHOW', tmp_path / 'lightshow')
    usb.mountpoint().mkdir()
    monkeypatch.setattr(usb.shutil, 'which', lambda name: '/usr/bin/' + name)
    active = [False]
    calls = []
    def run(args):
        calls.append(args)
        if args[0] == 'guestfish':
            return '/dev/sda1: vfat\n/dev/sda2: ext4\n'
        active[0] = args[0] != 'fusermount3'
        return ''
    monkeypatch.setattr(usb, 'mounted', lambda: active[0])
    monkeypatch.setattr(usb, 'run', run)
    return tmp_path / 'state', calls, active


def test_folder_read_write_and_eject_preserves_source(storage, tmp_path):
    data, calls, active = storage
    source = tmp_path / 'Music with spaces'
    source.mkdir()
    (source / 'track').write_text('keep')
    result = usb.request(data, {'operation': 'mount', 'kind': 'folder'}, str(source))
    assert result['mounted'] and not result['read_only']
    assert '-r' not in calls[0] and 'rw,nosuid,nodev' in calls[0]
    assert 'noexec' not in calls[0]
    assert '--no-allow-other' in calls[0]
    assert calls[0][-2] == str(source)
    with pytest.raises(ValueError, match='Eject'):
        usb.request(data, {'operation': 'mount'}, str(source))
    assert not usb.request(data, {'operation': 'eject'})['mounted']
    assert (source / 'track').read_text() == 'keep'
    assert calls[-1] == ['fusermount3', '-u', str(usb.mountpoint())]


def test_reject_unowned_mount(storage):
    data, calls, active = storage
    active[0] = True
    with pytest.raises(ValueError, match='unrecorded'):
        usb.request(data, {'operation': 'eject'})
    assert not calls


def test_existing_folder_mount_keeps_its_read_only_status(storage):
    data, _, active = storage
    data.mkdir()
    usb.atomic_json(data / 'usb-storage.json', {'owned': True, 'kind': 'folder', 'mountpoint': str(usb.mountpoint())})
    active[0] = True
    assert usb.status(data)['read_only']


def test_partition_selection_and_raw_readonly(storage, tmp_path):
    data, calls, _ = storage
    source = tmp_path / 'disk.img'
    source.write_bytes(b'fixture')
    with pytest.raises(ValueError, match='/dev/sda1, /dev/sda2'):
        usb.request(data, {'operation': 'mount', 'kind': 'image'}, str(source))
    result = usb.request(data, {'operation': 'mount', 'kind': 'image', 'partition': '/dev/sda2'}, str(source))
    assert result['read_only']
    assert '--format=raw' in calls[-1] and '--ro' in calls[-1]
    assert calls[-1][calls[-1].index('-m') + 1] == '/dev/sda2'


def test_iso(storage, tmp_path):
    data, calls, _ = storage
    source = tmp_path / 'disc.iso'
    source.touch()
    usb.request(data, {'operation': 'mount', 'kind': 'image'}, str(source))
    assert calls[0][0] == 'fuseiso' and 'ro,nosuid,nodev,noexec' in calls[0]


@pytest.mark.parametrize('bad', ['relative', '/dev/null'])
def test_reject_invalid_image(storage, bad):
    with pytest.raises(ValueError):
        usb.request(storage[0], {'operation': 'mount', 'kind': 'image'}, bad)
    assert not storage[1]


def test_refuse_nonempty_target_and_symlink(storage, tmp_path):
    data, calls, _ = storage
    source = tmp_path / 'source'
    source.mkdir()
    target = usb.mountpoint()
    (target / 'keep').touch()
    with pytest.raises(ValueError, match='not empty'):
        usb.request(data, {'operation': 'mount'}, str(source))
    (target / 'keep').unlink()
    target.rmdir()
    target.symlink_to(source)
    with pytest.raises(ValueError, match='symbolic link'):
        usb.request(data, {'operation': 'mount'}, str(source))
    assert not calls


def test_failed_eject_keeps_ownership(storage, tmp_path, monkeypatch):
    data, _, _ = storage
    source = tmp_path / 'source'
    source.mkdir()
    usb.request(data, {'operation': 'mount'}, str(source))
    def fail(args):
        raise RuntimeError('busy')
    monkeypatch.setattr(usb, 'run', fail)
    with pytest.raises(RuntimeError, match='busy'):
        usb.request(data, {'operation': 'eject'})
    assert usb.status(data)['owned']


def test_prepare_refuses_symlink(tmp_path, monkeypatch):
    real = tmp_path / 'real'
    real.mkdir()
    link = tmp_path / 'media'
    link.symlink_to(real)
    monkeypatch.setattr(usb, 'MEDIA', link)
    with pytest.raises(ValueError, match='symbolic link'):
        usb.prepare(os.getuid(), os.getgid())
    assert not list(real.iterdir())


def test_presence_requires_owned_real_mount(storage, tmp_path):
    data, _, active = storage
    active[0] = True
    assert usb.display_values(data)['GUI_usbMediaMounted'] == 0
    active[0] = False
    source = tmp_path / 'music'
    source.mkdir()
    usb.request(data, {'operation': 'mount'}, str(source))
    assert usb.display_values(data)['GUI_usbMediaMounted'] == 1
    usb.request(data, {'operation': 'eject'})
    assert usb.display_values(data)['GUI_usbMediaMounted'] == 0


def test_lightshow_alias_and_numeric_readback(storage, tmp_path):
    data, _, _ = storage
    source = tmp_path / 'shows'
    source.mkdir()
    usb.prepare(os.getuid(), os.getgid())
    usb.request(data, {'operation': 'mount'}, str(source))
    (usb.mountpoint() / 'LightShow').mkdir()  # fake mount fixture
    values = usb.display_values(data)
    assert values['GUI_usbLightshowMounted'] == 1
    assert all(type(v) is int for v in values.values())
    from vehicle_services import equivalent, decode_value
    assert all(equivalent(decode_value(str(v)), v) for v in values.values())
    usb.request(data, {'operation': 'eject'})
    assert not any(usb.display_values(data).values())


def test_prepare_preserves_existing_lightshow_path(storage):
    usb.LIGHTSHOW.mkdir()
    with pytest.raises(ValueError, match='already exists'):
        usb.prepare(os.getuid(), os.getgid())
    assert usb.LIGHTSHOW.is_dir()


def test_hash_helper_handles_spaces(tmp_path):
    import hashlib
    import subprocess
    folder = tmp_path / 'USB media'
    folder.mkdir()
    (folder / 'track.wav').touch()
    helper = Path(__file__).resolve().parents[1] / 'infotainment_lab/runtime/get-fs-hash-m3.sh'
    result = subprocess.run([str(helper), str(folder)], capture_output=True, text=True, check=True)
    assert result.stdout.strip() == hashlib.md5(b'.\n./track.wav\n').hexdigest()
    assert subprocess.run([str(helper), str(folder / 'missing')], capture_output=True).returncode != 0


def test_indexer_status_ignores_old_success(storage, tmp_path):
    data, _, _ = storage
    (data / 'session').mkdir(parents=True)
    log = data / 'session/center.log'
    log.write_text('library loaded: ' + str(usb.mountpoint()) + '\n')
    source = tmp_path / 'media-source'
    source.mkdir()
    usb.request(data, {'operation': 'mount'}, str(source))
    assert usb.status(data)['firmware_detection'] == 'Waiting for media indexer'
    with log.open('a') as out:
        out.write('Finished indexing 1 songs in ' + str(usb.mountpoint()) + '\n')
    assert usb.status(data)['firmware_detection'] == 'Media library indexed'
    usb.request(data, {'operation': 'eject'})
    assert usb.status(data)['firmware_detection'] == 'Not mounted'


def test_physical_source_rejects_internal_disks(tmp_path, monkeypatch):
    import usb_devices
    monkeypatch.setattr(usb_devices, 'linux_devices', lambda: [])
    with pytest.raises(ValueError, match='internal disks'):
        usb.validate_physical_source(Path('/dev/sda'))


def test_guestmount_runs_in_owned_service(storage):
    _, calls, _ = storage
    usb.launch_mount(['guestmount', '--ro', '--format=raw', '-a', '/tmp/fixture.img', '-m', '/dev/sda', str(usb.mountpoint())])
    assert calls[0][:3] == ['systemd-run', '--user', '--collect']
    assert '--unit=tsla-infotainment-usb-storage.service' in calls[0]
    assert '--no-fork' in calls[0] and '--ro' in calls[0]


def test_mount_table_detects_broken_fuse_without_stat(monkeypatch):
    target = str(usb.mountpoint())
    monkeypatch.setattr(Path, 'read_text', lambda self: f'123 1 0:44 / {target} ro - fuse /dev/fuse ro\n')
    monkeypatch.setattr(Path, 'stat', lambda *args, **kw: (_ for _ in ()).throw(OSError('broken FUSE')))
    assert usb.mounted()
