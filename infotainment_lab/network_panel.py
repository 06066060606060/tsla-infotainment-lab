"""Kernel-observed egress events and session-only blocking."""
import json
from datetime import datetime
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QWidget,QVBoxLayout,QHBoxLayout,QLabel,QPushButton,QTableWidget,QTableWidgetItem


class NetworkPanel(QWidget):
    def __init__(self,window):
        super().__init__();self.window=window;self.blocked=False;self.pending=False
        layout=QVBoxLayout(self)
        hint=QLabel('Native session only. Block all external IPv4/IPv6 traffic, including existing connections; localhost stays available. '
                    'Shows TCP connection packets and UDP/other outgoing traffic, not payloads. '
                    'DNS failures before a packet is sent are not visible. The last 500 events are retained; packet loss is reported.')
        hint.setWordWrap(True);layout.addWidget(hint)
        row=QHBoxLayout();self.refresh_button=QPushButton('Refresh');self.refresh_button.clicked.connect(self.refresh)
        self.toggle=QPushButton('Block all external connections');self.toggle.clicked.connect(self.change_policy)
        row.addWidget(self.refresh_button);row.addWidget(self.toggle);layout.addLayout(row)
        self.status=QLabel('Loading network status…');self.status.setWordWrap(True);layout.addWidget(self.status)
        self.table=QTableWidget(0,5);self.table.setHorizontalHeaderLabels(['Time','Protocol','Destination','Port','Decision'])
        self.table.setEditTriggers(QTableWidget.NoEditTriggers);self.table.horizontalHeader().setStretchLastSection(True);layout.addWidget(self.table)
        self.timer=QTimer(self);self.timer.setInterval(2000);self.timer.timeout.connect(self.refresh)
    def showEvent(self,event):
        super().showEvent(event);self.timer.start();self.refresh()
    def hideEvent(self,event):
        self.timer.stop();super().hideEvent(event)
    def send(self,payload):
        if self.pending:return
        if self.window.bridge.call('network','--payload',json.dumps(payload)):
            self.pending=True;self.toggle.setEnabled(False)
    def refresh(self):self.send({'operation':'status'})
    def change_policy(self):self.send({'operation':'policy','blocked':not self.blocked})
    def received(self,result):
        self.pending=False;self.toggle.setEnabled(True)
        if not result.get('ok'):
            self.status.setText(str(result.get('error',result)));return
        data=result['data'];self.blocked=bool(data.get('blocked'))
        self.toggle.setText('Allow external connections' if self.blocked else 'Block all external connections')
        status=('External traffic blocked' if self.blocked else 'External traffic allowed') if data.get('ready') else 'Not enforcing: '+data.get('error','observer unavailable')
        self.status.setText(status+f" · Observed: {data.get('observed',0)} · Lost: {data.get('lost',0)}")
        rows=list(reversed(data.get('events',[])));self.table.setRowCount(len(rows))
        for row,event in enumerate(rows):
            values=[datetime.fromtimestamp(event['time']).strftime('%H:%M:%S'),event['protocol'],event['destination'],str(event['port'] or ''),'Blocked' if event['blocked'] else 'Allowed (not proof of connection)']
            for col,value in enumerate(values):self.table.setItem(row,col,QTableWidgetItem(value))
