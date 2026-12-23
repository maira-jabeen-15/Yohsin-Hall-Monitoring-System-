import machine
import time
import json
import socket

# The RTC maintains the local date and time used by the closing-time check.
rtc = machine.RTC()
# Set the RTC to the current date and time before each run.
rtc.datetime((2026, 12, 25, 2, 18, 30, 0, 0))

# Pico W Wi-Fi settings
WIFI_SSID = "HUAWEI-2.4G-kZ7J"
WIFI_PASSWORD = "12345678"

# Seat and sensor thresholds
SEAT_ON_THRESHOLD = 45000
SEAT_OFF_THRESHOLD = 30000
DEBOUNCE_COUNT = 3
ITEM_TIMEOUT_SEC = 5
CLOSING_HOUR = 18
CLOSING_MIN = 30

BEEP_MS = 500
TIMEOUT_ALARM_MS = 3000

# Desks 2-4 use simulated FSR readings for the last three columns.
# Each row contains values for D2, D3, and D4 in that order.
DUMMY_FSR_READINGS = [
    [60000, 500, 500],
    [60000, 500, 60000],
    [500, 500, 60000],
    [500, 60000, 500],
    [500, 500, 500],
]
DUMMY_STEP_SEC = 30

# The system uses one shared buzzer for all desk alarms.
buzzer = machine.Pin(10, machine.Pin.OUT)


class Desk:
    """Model the sensors and status indicators for one library desk."""

    def __init__(self, name, ir_gpio, led_gpios=None, fsr_gpio=None, dummy_col=None):
        self.name = name
        self.ir = machine.Pin(ir_gpio, machine.Pin.IN)

        self.leds = None
        if led_gpios is not None:
            self.leds = [machine.Pin(p, machine.Pin.OUT) for p in led_gpios]

        self.fsr = machine.ADC(fsr_gpio) if fsr_gpio is not None else None
        self.dummy_col = dummy_col

        self.is_seated = False
        self.seat_counter = 0
        self.last_val = 0
        self.item = False
        self.ignore_item = False
        self.ignore_seat = False
        self.item_left_start = None
        self.alarm_fired = False
        self.alarm_until = None

    def set_leds(self, g=0, y=0, r=0, w=0):
        if self.leds is None:
            return
        self.leds[0].value(g)
        self.leds[1].value(y)
        self.leds[2].value(r)
        self.leds[3].value(w)

    def read_fsr(self, samples=15):
        """Return an averaged real FSR reading or a simulated desk reading."""
        if self.fsr is None:
            if is_closing_time():
                return 0
            step = (time.ticks_ms() // (DUMMY_STEP_SEC * 1000)) % len(DUMMY_FSR_READINGS)
            return DUMMY_FSR_READINGS[step][self.dummy_col]

        total = 0
        for _ in range(samples):
            total += self.fsr.read_u16()
            time.sleep_ms(2)
        return total // samples

    def update_seat(self):
        val = self.read_fsr()
        self.last_val = val

        if self.ignore_seat:
            if val < SEAT_OFF_THRESHOLD:
                self.ignore_seat = False
            else:
                self.is_seated = False
                self.seat_counter = 0
            return

        if not self.is_seated:
            if val > SEAT_ON_THRESHOLD:
                self.seat_counter += 1
                if self.seat_counter >= DEBOUNCE_COUNT:
                    self.is_seated = True
                    self.seat_counter = 0
            else:
                self.seat_counter = 0
        else:
            if val < SEAT_OFF_THRESHOLD:
                self.seat_counter += 1
                if self.seat_counter >= DEBOUNCE_COUNT:
                    self.is_seated = False
                    self.seat_counter = 0
            else:
                self.seat_counter = 0

    def has_item(self):
        raw = self.ir.value() == 0
        if self.ignore_item:
            if not raw:
                self.ignore_item = False
            return False
        return raw

    def reset(self):
        """Reset this desk after a staff member confirms that it is empty."""
        self.ignore_item = True
        self.ignore_seat = True
        self.is_seated = False
        self.seat_counter = 0
        self.item_left_start = None
        self.alarm_fired = False
        self.alarm_until = None


# Desk configuration: D1 has a real FSR and LEDs; D2-D4 use simulated FSR readings.
# LED order for D1: green, yellow, red, white.
desks = [
    Desk("D1", ir_gpio=9, led_gpios=(15, 13, 14, 12), fsr_gpio=28),
    Desk("D2", ir_gpio=3, dummy_col=0),
    Desk("D3", ir_gpio=4, dummy_col=1),
    Desk("D4", ir_gpio=5, dummy_col=2),
]


def is_closing_time():
    """Return True after the configured library closing time."""
    now = time.localtime()
    current_minutes = now[3] * 60 + now[4]
    closing_minutes = CLOSING_HOUR * 60 + CLOSING_MIN
    return current_minutes >= closing_minutes


def drive_buzzer(on):
    """Pulse the shared buzzer in 500 ms intervals while an alarm is active."""
    if on and (time.ticks_ms() // BEEP_MS) % 2 == 0:
        buzzer.value(1)
    else:
        buzzer.value(0)


# Wi-Fi connection and HTTP server
wlan = None
server = None
all_clear = False

try:
    import network
    wlan = network.WLAN(network.STA_IF)
    wlan.active(True)
    wlan.connect(WIFI_SSID, WIFI_PASSWORD)

    for _ in range(30):
        if wlan.isconnected():
            break
        time.sleep(1)

    if not wlan.isconnected():
        codes = {
            0: "idle",
            1: "still connecting",
            -1: "connection failed",
            -2: "network name not found",
            -3: "wrong password",
        }
        status = wlan.status()
        print("Wi-Fi problem:", codes.get(status, status))

        try:
            seen = []
            for network_info in wlan.scan():
                name = network_info[0].decode()
                if name and name not in seen:
                    seen.append(name)
            print("Networks the Pico can see:", seen)
        except Exception as e:
            print("Could not scan for networks:", e)
except Exception as e:
    print("No Wi-Fi available:", e)

if wlan is not None and wlan.isconnected():
    try:
        server = socket.socket()
        try:
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        except Exception:
            pass
        server.bind(("0.0.0.0", 80))
        server.listen(3)
        server.setblocking(False)
        print("=====================================================")
        print("Wi-Fi connected. Dashboard address:")
        print(wlan.ifconfig()[0])
        print("=====================================================")
    except Exception as e:
        print("Could not start the web server:", e)
        server = None
else:
    print("Wi-Fi NOT connected - running without the dashboard")


# Dashboard API

def build_status(closing):
    """Build the JSON status payload served to the dashboard."""
    now = time.ticks_ms()
    t = time.localtime()
    desk_list = []

    for i, d in enumerate(desks):
        away = 0
        if d.is_seated:
            state = "occupied"
        elif d.item:
            if d.item_left_start is not None:
                away = time.ticks_diff(now, d.item_left_start) // 1000
            state = "unattended" if away >= ITEM_TIMEOUT_SEC else "away"
        else:
            state = "available"

        desk_list.append({
            "id": i + 1,
            "state": state,
            "seated": d.is_seated,
            "item": d.item,
            "away_sec": away,
        })

    return {
        "time": "%02d:%02d:%02d" % (t[3], t[4], t[5]),
        "closing": closing,
        "all_clear": all_clear,
        "timeout": ITEM_TIMEOUT_SEC,
        "desks": desk_list,
    }


def respond(conn, code, text, body=""):
    head = ("HTTP/1.1 %d %s\r\n"
            "Content-Type: application/json\r\n"
            "Access-Control-Allow-Origin: *\r\n"
            "Access-Control-Allow-Methods: GET, OPTIONS\r\n"
            "Access-Control-Allow-Headers: *\r\n"
            "Access-Control-Allow-Private-Network: true\r\n"
            "Cache-Control: no-store\r\n"
            "Connection: close\r\n\r\n") % (code, text)
    conn.send((head + body).encode())


def serve(closing):
    """Handle one pending HTTP request, if one is available."""
    global all_clear
    if server is None:
        return

    try:
        conn, addr = server.accept()
    except OSError:
        return

    try:
        conn.settimeout(1)
        req = conn.recv(512)
        first = req.split(b"\r\n")[0].decode() if req else ""
        parts = first.split(" ")
        method = parts[0] if parts else ""
        path = parts[1] if len(parts) > 1 else "/"

        if method == "OPTIONS":
            respond(conn, 204, "No Content")
        elif path.startswith("/allclear"):
            all_clear = True
            respond(conn, 200, "OK", '{"ok": true}')
        elif path.startswith("/reset"):
            num = 0
            if "desk=" in path:
                try:
                    num = int(path.split("desk=")[1].split("&")[0])
                except ValueError:
                    num = 0

            if 1 <= num <= len(desks):
                desks[num - 1].reset()
                print("Desk", num, "reset to empty from the dashboard")
                respond(conn, 200, "OK", '{"ok": true}')
            else:
                respond(conn, 400, "Bad Request", '{"error": "bad desk number"}')
        elif path == "/" or path.startswith("/?"):
            respond(conn, 200, "OK", json.dumps(build_status(closing)))
        else:
            respond(conn, 404, "Not Found", '{"error": "not found"}')
    except Exception as e:
        print("Web request error:", e)
    finally:
        conn.close()


print("Library Monitoring Started (4 desks)...")
last_print = time.ticks_ms()
closed_msg = False

while True:
    closing = is_closing_time()
    now = time.ticks_ms()
    buzz = False
    anyone_left = False
    status = []

    for d in desks:
        d.update_seat()
        item = d.has_item()
        d.item = item

        if closing:
            if d.is_seated or item:
                d.set_leds(r=1)
                buzz = True
                anyone_left = True
                status.append(d.name + ":NOT CLEAR(" + ("seat " if d.is_seated else "") + ("ir" if item else "") + ")")
            else:
                d.set_leds()
                status.append(d.name + ":CLEAR")
        else:
            if d.is_seated:
                d.item_left_start = None
                d.alarm_fired = False
                d.set_leds(g=1)
                status.append(d.name + ":OCCUPIED")

            elif item:
                if d.item_left_start is None:
                    d.item_left_start = now

                elapsed = time.ticks_diff(now, d.item_left_start) // 1000

                if elapsed < ITEM_TIMEOUT_SEC:
                    d.set_leds(y=1)
                    status.append(d.name + ":ITEMS(" + str(ITEM_TIMEOUT_SEC - elapsed) + "s)")
                else:
                    d.set_leds(r=1)
                    status.append(d.name + ":TIMEOUT")
                    if not d.alarm_fired:
                        d.alarm_fired = True
                        d.alarm_until = time.ticks_add(now, TIMEOUT_ALARM_MS)

            else:
                d.item_left_start = None
                d.alarm_fired = False
                d.set_leds(w=1)
                status.append(d.name + ":AVAILABLE")

            if d.alarm_until is not None:
                if time.ticks_diff(d.alarm_until, now) > 0:
                    buzz = True
                else:
                    d.alarm_until = None

    if not closing:
        all_clear = False

    drive_buzzer(buzz)
    serve(closing)

    if closing and not anyone_left:
        if not closed_msg:
            print("Library Closed. Thank You.")
            closed_msg = True
    else:
        closed_msg = False

    if time.ticks_diff(now, last_print) >= 500:
        print(" | ".join(status), "| D1 FSR:", desks[0].last_val)
        last_print = now

    time.sleep_ms(50)
