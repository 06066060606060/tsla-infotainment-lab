import json,os,socket,threading
from pathlib import Path
import pytest
from infotainment_lab import network


def test_missing_observer_does_not_claim_block(monkeypatch):
    class Missing:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def settimeout(self,*args):pass
        def connect(self,*args):raise FileNotFoundError()
    monkeypatch.setattr(network.socket,'socket',lambda *args:Missing())
    assert not network.request({'operation':'status'})['ready']
    with pytest.raises(RuntimeError,match='setup'):
        network.request({'operation':'policy','blocked':True})


def test_root_setup_rejects_non_desktop_uid(tmp_path):
    with pytest.raises(ValueError):network.install(0,tmp_path)
