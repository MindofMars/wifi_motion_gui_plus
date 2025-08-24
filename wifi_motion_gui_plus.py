#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Wi-Fi Motion GUI PLUS (Windows 11, Intel AX201) — alternatywne wizualizacje
Nowości:
- Zakładki: wykres czasowy, HEATMAP (|ΔRSSI| w czasie), HISTOGRAM (rozkład |Δ|)
- "Motion meter" (pasek aktywności) z normalizacją do progu (Δ / thresh)
- Osobne Figury matplotlib na każdą wizualizację (brak subplots), brak wymuszania kolorów

Wymagania:
  pip install PySide6 matplotlib numpy
"""

import sys, os, re, csv, time, subprocess
from collections import deque
from dataclasses import dataclass
import numpy as np

from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt, QTimer, Signal, Slot, QObject, QThread
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.figure import Figure

# --------------- NETSH helpers ---------------

def run_netsh():
    systemroot = os.environ.get("SystemRoot", r"C:\Windows")
    candidates = ["netsh",
                  os.path.join(systemroot, "System32", "netsh.exe")]
    if sys.maxsize < 2**32:
        candidates.append(os.path.join(systemroot, "Sysnative", "netsh.exe"))
    last = None
    for p in candidates:
        try:
            cp = subprocess.run([p, "wlan", "show", "interfaces"],
                                capture_output=True, text=True, encoding="utf-8", timeout=4)
            return cp.returncode, cp.stdout, cp.stderr, p
        except Exception as e:
            last = e
    raise RuntimeError(f"Nie można uruchomić netsh: {last}")

SIGNAL_PATTERNS = [
    re.compile(r"^\s*Signal\s*:\s*(\d+)\s*%", re.IGNORECASE),
    re.compile(r"^\s*Sygna[lł]\s*:\s*(\d+)\s*%", re.IGNORECASE),
]
NAME_PATTERNS = [
    re.compile(r"^\s*Name\s*:\s*(.+)$", re.IGNORECASE),
    re.compile(r"^\s*Nazwa(?:\s+interfejsu)?\s*:\s*(.+)$", re.IGNORECASE),
]
STATE_PATTERNS = [
    re.compile(r"^\s*State\s*:\s*(.+)$", re.IGNORECASE),
    re.compile(r"^\s*Stan\s*:\s*(.+)$", re.IGNORECASE),
]
SSID_PATTERNS = [
    re.compile(r"^\s*SSID\s*:\s*(.*)$", re.IGNORECASE),
    re.compile(r"^\s*Identyfikator\s+SSID\s*:\s*(.*)$", re.IGNORECASE),
]

def _match(patterns, line):
    for p in patterns:
        m = p.match(line)
        if m: return m
    return None

def list_interfaces():
    rc, out, err, path = run_netsh()
    if rc != 0:
        raise RuntimeError(f"netsh rc={rc} path={path}\n{out}\n{err}")
    blocks = out.split("\n\n")
    res = []
    for blk in blocks:
        name = state = ssid = None; sig = None
        for line in blk.splitlines():
            m = _match(NAME_PATTERNS, line);  name  = m.group(1).strip() if m else name
            m = _match(STATE_PATTERNS, line); state = m.group(1).strip() if m else state
            m = _match(SSID_PATTERNS, line);  ssid  = m.group(1).strip() if m else ssid
            m = _match(SIGNAL_PATTERNS, line)
            if m:
                try: sig = int(m.group(1))
                except: sig = None
        if name:
            res.append({"name": name, "state": state or "", "ssid": ssid or "", "signal_pct": sig})
    return res

def read_interface(target: str | None):
    ifaces = list_interfaces()
    chosen = None
    if target:
        for it in ifaces:
            if it["name"].lower() == target.lower():
                chosen = it; break
        if not chosen and ifaces:
            chosen = ifaces[0]
    else:
        connected = [it for it in ifaces if it["state"].lower().startswith("connected") or it["state"].lower().startswith("połączony")]
        chosen = connected[0] if connected else (ifaces[0] if ifaces else None)
    if not chosen:
        raise RuntimeError("Brak interfejsów w outputcie netsh. Włącz Wi‑Fi i połącz się.")
    sig = chosen.get("signal_pct")
    rssi = sig/2 - 100 if isinstance(sig, int) else None
    chosen["rssi_dbm"] = rssi
    return chosen, ifaces

# --------------- Detection ---------------

def robust_sigma(values):
    if not values:
        return 0.5
    vals = np.asarray(values)
    med = np.median(vals)
    mad = np.median(np.abs(vals - med))
    return 1.4826 * mad if mad > 1e-9 else 0.2

@dataclass
class Params:
    interval_s: float = 0.5
    base_win_s: float = 60.0
    sig_win_s: float = 30.0
    k_sigma: float = 3.0
    min_db: float = 1.5
    persist_n: int = 3
    def alpha(self):
        n = max(1.0, self.base_win_s / max(0.05, self.interval_s))
        return 2.0 / (n + 1.0)
    def maxlen_sigma(self):
        return max(10, int(self.sig_win_s / max(0.05, self.interval_s)))

class Detector:
    def __init__(self, p: Params):
        self.p = p
        self.mean = None
        self.win = deque(maxlen=p.maxlen_sigma())
        self.in_motion = False
        self.above = 0
    def update_params(self, p: Params):
        self.p = p
        self.win = deque(self.win, maxlen=p.maxlen_sigma())
    def update(self, x):
        a = self.p.alpha()
        self.mean = x if self.mean is None else (1 - a) * self.mean + a * x
        self.win.append(x)
        sigma = robust_sigma(self.win)
        delta = abs(x - self.mean)
        thresh = max(self.p.k_sigma * sigma, self.p.min_db)
        above = delta > thresh
        self.above = self.above + 1 if above else 0
        if not self.in_motion and self.above >= self.p.persist_n:
            self.in_motion = True
        elif self.in_motion and not above:
            self.in_motion = False
        score = delta / max(1e-6, thresh)  # 1.0 ~ na progu
        return {"baseline": self.mean, "sigma": sigma, "delta": delta, "thresh": thresh,
                "motion": self.in_motion, "score": score}

# --------------- Plot widgets ---------------

class TimeSeries(QtWidgets.QWidget):
    def __init__(self, parent=None, buffer_seconds=600):
        super().__init__(parent)
        self.buf = buffer_seconds
        self.t = deque(); self.rssi = deque(); self.base = deque(); self.hi = deque(); self.lo = deque()
        self.fig = Figure(figsize=(8,4), tight_layout=True)
        self.canvas = FigureCanvas(self.fig)
        self.ax = self.fig.add_subplot(111)
        self.ax.set_xlabel("Czas [s]"); self.ax.set_ylabel("RSSI [dBm]")
        (self.l_rssi,) = self.ax.plot([], [], label="RSSI")
        (self.l_base,) = self.ax.plot([], [], label="EWMA")
        (self.l_hi,)   = self.ax.plot([], [], label="Próg +")
        (self.l_lo,)   = self.ax.plot([], [], label="Próg -")
        self.ax.legend(loc="best")
        lay = QtWidgets.QVBoxLayout(self); lay.addWidget(self.canvas)
    def append(self, t, rssi, baseline, thresh):
        self.t.append(t); self.rssi.append(rssi); self.base.append(baseline)
        self.hi.append(baseline + thresh); self.lo.append(baseline - thresh)
        tmin = t - self.buf
        while self.t and self.t[0] < tmin:
            self.t.popleft(); self.rssi.popleft(); self.base.popleft(); self.hi.popleft(); self.lo.popleft()
    def redraw(self):
        self.l_rssi.set_data(self.t, self.rssi); self.l_base.set_data(self.t, self.base)
        self.l_hi.set_data(self.t, self.hi); self.l_lo.set_data(self.t, self.lo)
        if self.t:
            xmin, xmax = self.t[0], self.t[-1]
            self.ax.set_xlim(xmin, xmax if xmax - xmin > 5 else xmin + 5)
            yall = list(self.rssi)+list(self.base)+list(self.hi)+list(self.lo)
            ymin, ymax = min(yall), max(yall); pad = max(2.0, 0.1*(ymax-ymin if ymax>ymin else 10.0))
            self.ax.set_ylim(ymin - pad, ymax + pad)
        self.canvas.draw_idle()

class Heatmap(QtWidgets.QWidget):
    """Heatmapa |ΔRSSI| w czasie (kolumny = czas)."""
    def __init__(self, parent=None, cols=240, vmin=0.0, vmax=6.0):
        super().__init__(parent)
        self.cols = cols
        self.vmin = vmin
        self.vmax = vmax
        self.data = np.zeros((1, cols), dtype=float)  # 1 wiersz (bo jeden kanał), dużo kolumn
        self.fig = Figure(figsize=(8,3), tight_layout=True)
        self.canvas = FigureCanvas(self.fig)
        self.ax = self.fig.add_subplot(111)
        self.ax.set_xlabel("Czas (kolumny)"); self.ax.set_ylabel("|Δ| [dB]")
        self.im = self.ax.imshow(self.data, aspect='auto', vmin=self.vmin, vmax=self.vmax, origin='lower')
        lay = QtWidgets.QVBoxLayout(self); lay.addWidget(self.canvas)
    def append(self, delta):
        self.data = np.roll(self.data, -1, axis=1)
        self.data[:, -1] = delta
    def redraw(self):
        self.im.set_data(self.data)
        self.canvas.draw_idle()

class Histogram(QtWidgets.QWidget):
    """Histogram ostatnich |Δ| (rozkład intensywności ruchu)."""
    def __init__(self, parent=None, window=600):
        super().__init__(parent)
        self.window = window
        self.values = deque(maxlen=window)
        self.fig = Figure(figsize=(8,3), tight_layout=True)
        self.canvas = FigureCanvas(self.fig)
        self.ax = self.fig.add_subplot(111)
        self.ax.set_xlabel("|Δ| [dB]"); self.ax.set_ylabel("Liczność")
        self.bars = None
        lay = QtWidgets.QVBoxLayout(self); lay.addWidget(self.canvas)
    def append(self, delta):
        self.values.append(abs(float(delta)))
    def redraw(self):
        self.ax.cla()
        self.ax.set_xlabel("|Δ| [dB]"); self.ax.set_ylabel("Liczność")
        if self.values:
            vals = np.array(self.values)
            bins = np.linspace(0, max(6.0, vals.max()*1.1), 30)
            h, edges = np.histogram(vals, bins=bins)
            centers = 0.5*(edges[1:]+edges[:-1])
            self.ax.bar(centers, h, width=(edges[1]-edges[0]))
        self.canvas.draw_idle()

# --------------- Worker ---------------

class Worker(QtCore.QObject):
    sample = Signal(dict); finished = Signal(); interfaces = Signal(list); status = Signal(str)
    def __init__(self):
        super().__init__()
        self._run = False
        self._iface = None
        self.p = Params()
        self.det = Detector(self.p)
        self._t0 = None
    @Slot(str, Params)
    def start(self, iface, params):
        self._run = True
        self._iface = iface
        self.p = params
        self.det.update_params(params)
        self._t0 = time.time()
        self.loop()
    @Slot()
    def stop(self): self._run = False
    def loop(self):
        if not self._run:
            self.finished.emit(); return
        t0 = time.time()
        try:
            data, ifs = read_interface(self._iface)
            if int(t0) % 5 == 0: self.interfaces.emit(ifs)
            rssi = data.get("rssi_dbm")
            if rssi is None:
                self.status.emit("Brak Signal% (połącz Wi‑Fi).")
            else:
                d = self.det.update(rssi)
                t = t0 - self._t0
                payload = {"t": t, "name": data.get("name",""), "ssid": data.get("ssid",""),
                           "rssi": rssi, "baseline": d["baseline"], "delta": d["delta"],
                           "thresh": d["thresh"], "motion": d["motion"], "score": d["score"]}
                self.sample.emit(payload)
        except Exception as e:
            self.status.emit(str(e))
        interval = max(0.1, self.p.interval_s)
        elapsed = time.time() - t0
        QtCore.QTimer.singleShot(max(1, int((interval - elapsed)*1000)), self.loop)

# --------------- MainWindow ---------------

class Main(QtWidgets.QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Wi‑Fi Motion (PLUS)")
        self.resize(1200, 800)
        central = QtWidgets.QWidget(); self.setCentralWidget(central)
        main = QtWidgets.QHBoxLayout(central)

        # Left: controls + meter + info
        left = QtWidgets.QVBoxLayout()
        ctrl = QtWidgets.QGridLayout()
        row = 0
        self.ifcombo = QtWidgets.QComboBox(); self.btn_refresh = QtWidgets.QPushButton("Odśwież")
        ctrl.addWidget(QtWidgets.QLabel("Interfejs:"), row,0); ctrl.addWidget(self.ifcombo, row,1); ctrl.addWidget(self.btn_refresh, row,2); row+=1

        self.sb_interval = QtWidgets.QDoubleSpinBox(); self.sb_interval.setRange(0.1,5.0); self.sb_interval.setValue(0.5)
        self.sb_base = QtWidgets.QDoubleSpinBox(); self.sb_base.setRange(5,600); self.sb_base.setValue(60)
        self.sb_sig = QtWidgets.QDoubleSpinBox(); self.sb_sig.setRange(5,600); self.sb_sig.setValue(30)
        self.sb_k = QtWidgets.QDoubleSpinBox(); self.sb_k.setRange(0.5,10); self.sb_k.setValue(3.0)
        self.sb_min = QtWidgets.QDoubleSpinBox(); self.sb_min.setRange(0.1,10); self.sb_min.setValue(1.5)
        self.sb_N = QtWidgets.QSpinBox(); self.sb_N.setRange(1,20); self.sb_N.setValue(3)

        ctrl.addWidget(QtWidgets.QLabel("Okres [s]:"), row,0); ctrl.addWidget(self.sb_interval, row,1); row+=1
        ctrl.addWidget(QtWidgets.QLabel("Okno EWMA [s]:"), row,0); ctrl.addWidget(self.sb_base, row,1); row+=1
        ctrl.addWidget(QtWidgets.QLabel("Okno σ [s]:"), row,0); ctrl.addWidget(self.sb_sig, row,1); row+=1
        ctrl.addWidget(QtWidgets.QLabel("k·σ:"), row,0); ctrl.addWidget(self.sb_k, row,1); row+=1
        ctrl.addWidget(QtWidgets.QLabel("min próg [dB]:"), row,0); ctrl.addWidget(self.sb_min, row,1); row+=1
        ctrl.addWidget(QtWidgets.QLabel("Trwałość N:"), row,0); ctrl.addWidget(self.sb_N, row,1); row+=1

        self.btn_start = QtWidgets.QPushButton("Start"); self.btn_stop = QtWidgets.QPushButton("Stop"); self.btn_stop.setEnabled(False)
        ctrl.addWidget(self.btn_start, row,1); ctrl.addWidget(self.btn_stop, row,2); row+=1

        left.addLayout(ctrl)

        # Motion meter
        meter_box = QtWidgets.QGroupBox("Aktywność (Δ/Próg)")
        vb = QtWidgets.QVBoxLayout(meter_box)
        self.meter = QtWidgets.QProgressBar()
        self.meter.setRange(0, 200)  # 100 = na progu, 200 = 2x próg
        self.lbl_score = QtWidgets.QLabel("0.00 × próg")
        vb.addWidget(self.meter); vb.addWidget(self.lbl_score)
        left.addWidget(meter_box)

        # Current values
        info = QtWidgets.QGroupBox("Bieżące wartości")
        g = QtWidgets.QGridLayout(info)
        self.l_iface = QtWidgets.QLabel("iface: —")
        self.l_ssid = QtWidgets.QLabel("SSID: —")
        self.l_rssi = QtWidgets.QLabel("RSSI: — dBm")
        self.l_base = QtWidgets.QLabel("EWMA: — dBm")
        self.l_delta = QtWidgets.QLabel("Δ: — dB")
        self.l_thresh = QtWidgets.QLabel("próg: — dB")
        self.badge = QtWidgets.QLabel("SPOKÓJ"); self.badge.setAlignment(Qt.AlignCenter); self.badge.setFrameShape(QtWidgets.QFrame.Box)
        g.addWidget(self.l_iface,0,0,1,2); g.addWidget(self.l_ssid,1,0,1,2)
        g.addWidget(self.l_rssi,2,0); g.addWidget(self.l_base,2,1)
        g.addWidget(self.l_delta,3,0); g.addWidget(self.l_thresh,3,1)
        g.addWidget(self.badge,4,0,1,2)
        left.addWidget(info)

        left.addStretch(1)
        main.addLayout(left, 0)

        # Right: tabs with separate plots
        tabs = QtWidgets.QTabWidget()
        self.tab_ts = TimeSeries()
        self.tab_heat = Heatmap(cols=240, vmin=0.0, vmax=6.0)
        self.tab_hist = Histogram(window=600)
        tabs.addTab(self.tab_ts, "Czasowy")
        tabs.addTab(self.tab_heat, "Heatmap |Δ|")
        tabs.addTab(self.tab_hist, "Histogram |Δ|")
        main.addWidget(tabs, 1)

        # Thread/worker
        self.thread = None; self.worker = None

        # Signals
        self.btn_refresh.clicked.connect(self.refresh_ifaces)
        self.btn_start.clicked.connect(self.on_start)
        self.btn_stop.clicked.connect(self.on_stop)

        # Timers to redraw each plot separately
        self.t_ts = QTimer(self); self.t_ts.setInterval(100); self.t_ts.timeout.connect(self.tab_ts.redraw); self.t_ts.start()
        self.t_heat = QTimer(self); self.t_heat.setInterval(150); self.t_heat.timeout.connect(self.tab_heat.redraw); self.t_heat.start()
        self.t_hist = QTimer(self); self.t_hist.setInterval(400); self.t_hist.timeout.connect(self.tab_hist.redraw); self.t_hist.start()

        self.refresh_ifaces()

    def params(self) -> Params:
        return Params(interval_s=float(self.sb_interval.value()),
                      base_win_s=float(self.sb_base.value()),
                      sig_win_s=float(self.sb_sig.value()),
                      k_sigma=float(self.sb_k.value()),
                      min_db=float(self.sb_min.value()),
                      persist_n=int(self.sb_N.value()))

    @Slot()
    def refresh_ifaces(self):
        try:
            _, ifaces = read_interface(None)
            self.ifcombo.clear()
            for it in ifaces:
                self.ifcombo.addItem(f"{it['name']} [{it['state']}] {it.get('ssid','')}", userData=it['name'])
        except Exception as e:
            QtWidgets.QMessageBox.warning(self, "Błąd", str(e))

    @Slot()
    def on_start(self):
        if self.worker: return
        iface = self.ifcombo.currentData()
        p = self.params()
        self.thread = QThread(self)
        self.worker = Worker()
        self.worker.moveToThread(self.thread)
        self.worker.sample.connect(self.on_sample)
        self.worker.interfaces.connect(self.on_interfaces)
        self.worker.status.connect(lambda s: self.statusBar().showMessage(s, 3000))
        self.worker.finished.connect(self.on_finished)
        self.thread.started.connect(lambda: self.worker.start(iface, p))
        self.thread.start()
        self.btn_start.setEnabled(False); self.btn_stop.setEnabled(True)

    @Slot()
    def on_stop(self):
        if self.worker: self.worker.stop()

    @Slot()
    def on_finished(self):
        if self.thread:
            self.thread.quit(); self.thread.wait(1000)
        self.thread = None; self.worker = None
        self.btn_start.setEnabled(True); self.btn_stop.setEnabled(False)

    @Slot(list)
    def on_interfaces(self, ifaces):
        cur = self.ifcombo.currentData()
        self.ifcombo.blockSignals(True); self.ifcombo.clear()
        for it in ifaces:
            self.ifcombo.addItem(f"{it['name']} [{it['state']}] {it.get('ssid','')}", userData=it['name'])
        if cur is not None:
            idx = self.ifcombo.findData(cur)
            if idx >= 0: self.ifcombo.setCurrentIndex(idx)
        self.ifcombo.blockSignals(False)

    @Slot(dict)
    def on_sample(self, d):
        # info
        self.l_iface.setText(f"iface: {d.get('name','—')}")
        self.l_ssid.setText(f"SSID: {d.get('ssid','—')}")
        self.l_rssi.setText(f"RSSI: {d['rssi']:.1f} dBm")
        self.l_base.setText(f"EWMA: {d['baseline']:.1f} dBm")
        self.l_delta.setText(f"Δ: {d['delta']:.2f} dB")
        self.l_thresh.setText(f"próg: {d['thresh']:.2f} dB")
        self.badge.setText("RUCH" if d["motion"] else "SPOKÓJ")

        # plots
        self.tab_ts.append(d["t"], d["rssi"], d["baseline"], d["thresh"])
        self.tab_heat.append(abs(d["delta"]))
        self.tab_hist.append(abs(d["delta"]))

        # meter (0..200)
        score = float(d["score"])
        self.meter.setValue(int(max(0, min(2.0, score))*100))
        self.lbl_score.setText(f"{score:.2f} × próg")

def main():
    app = QtWidgets.QApplication(sys.argv)
    w = Main(); w.show()
    sys.exit(app.exec())

if __name__ == "__main__":
    main()
