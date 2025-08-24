# 📡 Wi-Fi Motion GUI PLUS

Desktop application for **motion visualization based on Wi-Fi RSSI fluctuations**.  
Aimed at Windows 11 (tested with Intel AX201).  

Aplikacja desktopowa do **wizualizacji ruchu na podstawie zmian sygnału Wi-Fi (RSSI)**.  
Działa na Windows 11 (testowane na Intel AX201).  

---

## ✨ Features / Funkcje
- 📈 Time series plot of RSSI with detection thresholds  
  📈 Wykres czasowy RSSI z progami detekcji  
- 🔥 **Heatmap** of |ΔRSSI| over time  
  🔥 **Heatmapa** wartości |ΔRSSI| w czasie  
- 📊 **Histogram** of |Δ| distribution (motion intensity)  
  📊 **Histogram** rozkładu zmian |Δ| (intensywność ruchu)  
- 🎚️ "Motion meter" – real-time activity bar normalized to threshold  
  🎚️ "Motion meter" – pasek aktywności z normalizacją do progu  
- ⚙️ Configurable motion detection parameters (EWMA window, σ window, k·σ, min threshold, persistence N)  
  ⚙️ Konfigurowalne parametry detekcji ruchu (okno EWMA, okno σ, k·σ, minimalny próg, trwałość N)  
- 🖥️ PySide6 GUI with tabs and separate matplotlib figures  
  🖥️ GUI w PySide6 z zakładkami i osobnymi figurami matplotlib  

---

## ⚙️ Requirements / Wymagania
```bash
pip install PySide6 matplotlib numpy
