# Indoor

Indoor shows live CO₂, temperature and relative humidity from the Arduino Uno R3 and SCD41. Each card and graph uses the USB sample produced when the firmware updates the OLED. CO₂ displays in whole ppm, and temperature and humidity display to one decimal. The serial packet contains two decimal places, so a value near a rounding boundary can differ from the OLED by one last digit. The browser polls every two seconds.

## Run on the laptop

Connect the Uno and close other apps using its serial port. In the repository folder run:

```powershell
python bridge.py --port COM7
```

Open http://localhost:8765. Use the port assigned to the Uno in Device Manager if it changes. Python 3.10+ and the bundled pyserial driver are sufficient. Close the bridge with Ctrl+C before using the [desktop study tools](README.txt).

## Read the dashboard

Good requires CO₂ at or below 1,000 ppm, temperature from 20 to 26 °C and humidity from 30 to 60%. Any reading outside these project ranges needs attention. Invalid packets, a disconnected sensor and readings older than seven seconds give an unknown assessment. The desktop's timed ventilation alert still uses a six-sample average.

The overview includes recent samples and a selectable 15-minute or one-hour chart. Recordings lists saved sessions and exports CSV. Hardware shows a scroll-controlled schematic of the enclosure, OLED, sensor, lens and Uno. The brand artwork is [Indoor.png](Indoor.png).

## Connect a phone by QR

On Windows, double-click `Start Monitor.bat` (Python 3.10+ must be on PATH or available through the Python launcher). It installs the QR dependency on first use if needed and starts the web bridge on COM7. Alternatively:

```powershell
python -m pip install -r requirements-pairing.txt
python bridge.py --port COM7 --host 0.0.0.0
```

1. Open http://localhost:8765 on the laptop.
2. Click **Connect mobile device**.
3. Scan the QR code with the phone camera and open the link. Both devices must be on the same accessible trusted Wi-Fi/LAN.
4. Live readings and recordings are available without typing an IP or token. Refreshing the same tab keeps the paired session; a new tab, expired session or restarted bridge may require another scan.

The QR code is generated locally, expires after 120 seconds, and can be used only once. Each paired browser has a separate credential (valid for 24 hours, in memory on the bridge). Manage or disconnect devices from the laptop's pairing dialog. No master token appears in the QR. To retain manual token access, set INDOOR_MONITOR_TOKEN to a private random token of at least 16 characters before starting the bridge. Otherwise a random master token is generated in memory.

If the wrong network adapter is selected, run `ipconfig` and use the Wi-Fi IPv4 address with `--lan-ip 192.168.1.42` (replace the example). If the phone cannot reach the site, check Windows Firewall for inbound TCP 8765 on the Private network profile, disconnect VPN if necessary, and avoid guest Wi-Fi with client isolation. Do not disable the firewall or forward this port on your router. HTTP on the LAN is not encrypted. Use a trusted private network only. For laptop-only mode, omit --host.

Run only one bridge and close Arduino Serial Monitor or desktop.py before starting it. If COM7 is busy, close the older program rather than starting a second bridge. A second bridge on the same HTTP port fails before opening the serial port.

## Verify

Run python -m unittest discover -v with NumPy installed for the existing model tests, and node --check web/app.js and node --check web/pairing.js for the dashboard. Install the QR dependency before running test_pairing.py. Recordings remain under data/.
