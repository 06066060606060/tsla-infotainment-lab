import json
from types import SimpleNamespace
from PySide6.QtWidgets import QApplication
from infotainment_lab.network_panel import NetworkPanel


def test_policy_toggle_and_observed_events():
    app=QApplication.instance() or QApplication([])
    calls=[]
    def call(*args):calls.append(args);return True
    panel=NetworkPanel(SimpleNamespace(bridge=SimpleNamespace(call=call)))
    panel.received({'ok':True,'data':{'ready':True,'blocked':False,'observed':1,'lost':2,'events':[
        {'time':0,'protocol':'TCP','destination':'192.0.2.1','port':443,'blocked':False}]}})
    assert panel.table.rowCount()==1 and 'Lost: 2' in panel.status.text()
    panel.change_policy()
    assert json.loads(calls[-1][-1])=={'operation':'policy','blocked':True}
    assert not panel.toggle.isEnabled()
    panel.received({'ok':False,'error':'Kernel readback failed'})
    assert not panel.blocked and panel.toggle.isEnabled()
    panel.received({'ok':True,'data':{'ready':False,'blocked':True,'error':'Restart session','events':[]}})
    assert 'Not enforcing' in panel.status.text()
    panel.close()
