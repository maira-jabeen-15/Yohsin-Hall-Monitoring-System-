import machine
import time
from machine import RTC # RTC= REAL TIME  CLOCK, inbuilt function of pico that gives us real time

rtc = RTC() #no clue calling function 
# (year, month, day, weekday, hour, minute, second, 0). Weekday: Monday = 0 ... Wednesday = 2
# SET THIS TO THE REAL CURRENT TIME BEFORE EACH RUN (the closing check depends on it)
rtc.datetime((2026, 12, 25, 2, 18, 30, 0, 0)) #setting date, time(year,month, date, #COMPLETE IT AI, 18-time 30-mins, seconds  )

# ------ Wi-Fi settings (Pico W only, 2.4 GHz network) ------
WIFI_SSID = "HUAWEI-2.4G-kZ7J"
WIFI_PASSWORD = "12345678"
###important

# ------ Thresholds and Settings ------
SEAT_ON_THRESHOLD = 45000    # Value needed to trigger OCCUPIED 45000 and above gives occupied
#gap between 30000 and 45000 is because of the 
SEAT_OFF_THRESHOLD = 30000   # Value must drop below this to trigger EMPTY (Hysteresis)
DEBOUNCE_COUNT = 3           # Consecutive readings needed to confirm a state change
#theres a slight delay when we put our hand on sensor, it gives us multiple readings at once, keeps jumping occupied n unoccupied so juts add debunce to keep it stable
#it says to read after 3 seconds
ITEM_TIMEOUT_SEC = 5         # TESTING value. Use 1200 for the real 20-minute countdown
CLOSING_HOUR = 18            # Library closing hour (18 = 6 PM)
CLOSING_MIN = 30             # Library closing minute (30 = 6:30 PM)

BEEP_MS = 500                # one beep = 500 ms on, 500 ms off # alarm goes off for 500millisecs
TIMEOUT_ALARM_MS = 3000      # how long the buzzer sounds when a desk turns red (3 beeps)

# Dummy FSR readings (0-65535) for desks 2-4, since only desk 1 has a real FSR.
# Each row = [D2, D3, D4]. The code moves to the next row every DUMMY_STEP_SEC seconds.
# Above SEAT_ON_THRESHOLD = seated, below SEAT_OFF_THRESHOLD = empty.
DUMMY_FSR_READINGS = [
    [60000, 500, 500],
    [60000, 500, 60000],
    [500, 500, 60000],
    [500, 60000, 500],
    [500, 500, 500],
] 
DUMMY_STEP_SEC = 30    # each dummy row lasts 30 s (full cycle = 5 rows x 30 s = 150 s)
# every 30 sec list changes
# ------ The ONE shared buzzer ------
buzzer = machine.Pin(10, machine.Pin.OUT)

#########-----GUI--------#####################
# ------ One Desk = one IR sensor + one set of 4 LEDs (+ FSR on desk 1 only) ------
class Desk:
    def __init__(self, name, ir_gpio, led_gpios=None, fsr_gpio=None, dummy_col=None):
        self.name = name
        self.ir = machine.Pin(ir_gpio, machine.Pin.IN)
        # LEDs are optional: a desk with led_gpios=None has no lights
        self.leds = None
        if led_gpios is not None:
            self.leds = [machine.Pin(p, machine.Pin.OUT) for p in led_gpios]

        # Real FSR if a pin is given, otherwise dummy readings
        self.fsr = machine.ADC(fsr_gpio) if fsr_gpio is not None else None
        self.dummy_col = dummy_col      # column in DUMMY_FSR_READINGS

        self.is_seated = False
        self.seat_counter = 0
        self.last_val = 0               # last FSR value, shown in the terminal for debugging
        self.item = False               # latest IR reading (True = item detected)
        self.ignore_item = False        # set by the dashboard reset: ignore the IR until it reads clear
        self.ignore_seat = False        # set by the dashboard reset: ignore the seat until it reads empty
        self.item_left_start = None     # ticks_ms when items were first left
        self.alarm_fired = False        # so the red-timeout buzzer sounds once
        self.alarm_until = None         # ticks_ms until which the timeout alarm sounds

    def set_leds(self, g=0, y=0, r=0, w=0):
        if self.leds is None:
            return                      # this desk has no lights
        self.leds[0].value(g)
        self.leds[1].value(y)
        self.leds[2].value(r)
        self.leds[3].value(w)

    def read_fsr(self, samples=15):
        """Real FSR: average several readings. Dummy desks: value from DUMMY_FSR_READINGS."""
        if self.fsr is None:
            if is_closing_time():
                return 0            # closing time: dummy desks are never "seated"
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
                self.ignore_seat = False    # the seat is really empty again, resume normal readings
            else:
                self.is_seated = False      # staff reset this desk, so count it as empty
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
        raw = self.ir.value() == 0      # IR module outputs 0 when it sees something
        if self.ignore_item:
            if not raw:
                self.ignore_item = False    # the IR reads clear again, resume normal readings
            return False                    # staff reset this desk, so count it as empty
        return raw

    def reset(self):
        """Staff pressed 'Reset to empty' on the dashboard."""
        self.ignore_item = True
        self.ignore_seat = True
        self.is_seated = False
        self.seat_counter = 0
        self.item_left_start = None
        self.alarm_fired = False
        self.alarm_until = None

####################################################################################################################################
# ------ Desk setup ------
# Desk 1: real FSR + IR + LEDs. Desks 2-4: real IR sensor only (no LEDs), dummy FSR readings.
# LED order: (green, yellow, red, white)
desks = [
    Desk("D1", ir_gpio=9, led_gpios=(15, 13, 14, 12), fsr_gpio=28),
    Desk("D2", ir_gpio=3, dummy_col=0),
    Desk("D3", ir_gpio=4, dummy_col=1),
    Desk("D4", ir_gpio=5, dummy_col=2),
]
##setting up desks and their pin numbers

# ------ Helper functions ------
def is_closing_time(): #from github
    now = time.localtime() # returning current time, setting it as now time
    current_minutes = now[3] * 60 + now[4]      #checking minutes
    closing_minutes = CLOSING_HOUR * 60 + CLOSING_MIN  #
    return current_minutes >= closing_minutes  #if current mins is greater than 6:30 

#
def drive_buzzer(on):
    """Non-blocking beeping: the buzzer pulses on/off while 'on' is True."""
    if on and (time.ticks_ms() // BEEP_MS) % 2 == 0:     #our buzzer has to be on for 500ms, agafr 500ms nahi hue tou keep buzzing else off 
        buzzer.value(1)
    else:
        buzzer.value(0)

#####################################################WIFI###############################################################################
# ------ Wi-Fi + small web server (the dashboard page asks the Pico for this) ------
import json
import socket

wlan = None
server = None
all_clear = False       # set when staff press "All clear" on the dashboard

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
        codes = {0: "idle", 1: "still connecting", -1: "connection failed",
                 -2: "network name not found", -3: "wrong password"}
        st = wlan.status()
        print("Wi-Fi problem:", codes.get(st, st))
        try:
            seen = []
            for n in wlan.scan():
                name = n[0].decode()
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
        print("Wi-Fi connected. TYPE THIS ADDRESS INTO THE DASHBOARD:")
        print(wlan.ifconfig()[0])
        print("=====================================================")
    except Exception as e:
        print("Could not start the web server:", e)
        server = None
else:
    print("Wi-Fi NOT connected - running without the dashboard")
############################################END of WIFI##########################################################################
############################################DASHBARD################################################################################
def build_status(closing):
    """The JSON the dashboard page reads."""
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
    """Answer one waiting browser request (does nothing if nobody is asking)."""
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
########################################################################################################################################

print("Library Monitoring Started (4 desks)...")
last_print = time.ticks_ms()  #starts a timer
closed_msg = False            #if closing message is false, program keeps running. 

while True:
    closing = is_closing_time() #check if 6:30 or no
    now = time.ticks_ms() #timer setting to start the timer now
    buzz = False           #buzzer not started beeping
    anyone_left = False     #ths is for closing time, it confirms no one is there if it is false
    status = []             #list to show if someone is on a seat and if so then which seat

    for d in desks:         #cycling through desk lists 
        d.update_seat()     #calls update_seat() which????? no clue
        item = d.has_item()  #No clue pls answer
        d.item = item

        # ---- Closing time logic ----
        if closing:
            if d.is_seated or item:   #if c,osing, check if person or items
                d.set_leds(r=1)    #ons led led
                buzz = True        #activates buzzer
                anyone_left = True  #means somebody is there
                status.append(d.name + ":NOT CLEAR(" + ("seat " if d.is_seated else "") + ("ir" if item else "") + ")") 
                            #d.name comes from fucntion upar #ai pls elaboa=rate
            else:
                d.set_leds()
                status.append(d.name + ":CLEAR")
                   #all desks clear, turn leds off
        # ---- Normal opening hours ----
        else:
            if d.is_seated:                           #if someones sitting
                d.item_left_start = None              #item_left_start(which starts timer if item is there), but this sets it to none to say the person is there dont start timer
                d.alarm_fired = False       
                d.set_leds(g=1)
                status.append(d.name + ":OCCUPIED")

            elif item:                  #if item present 
                if d.item_left_start is None:    
                    d.item_left_start = now   #startng clock
                elapsed = time.ticks_diff(now, d.item_left_start) // 1000   #checking how much time since timer started 

                if elapsed < ITEM_TIMEOUT_SEC: #if elapsed time is less than threshold
                    d.set_leds(y=1) #turns yellow
                    status.append(d.name + ":ITEMS(" + str(ITEM_TIMEOUT_SEC - elapsed) + "s)")  #prints the desk status (occupied, items etc)
                else:
                    d.set_leds(r=1)   #eapsed time > 20min/5s start red led
                    status.append(d.name + ":TIMEOUT")  #timeout 
                    if not d.alarm_fired:          #IF BUZZEER HASNT BUZZED THEN SET IT TO TRUE
                        d.alarm_fired = True
                        d.alarm_until = time.ticks_add(now, TIMEOUT_ALARM_MS)  #how much time passed since rung

            else:  #if theres nothing on desk neither any items
                d.item_left_start = None
                d.alarm_fired = False
                d.set_leds(w=1)   #WHITELED ONS
                status.append(d.name + ":AVAILABLE")  #INDICATES AVAILABLE

            # timeout alarm still sounding for this desk? 
            if d.alarm_until is not None:    #######NO CLUE
                if time.ticks_diff(d.alarm_until, now) > 0:
                    buzz = True
                else:
                    d.alarm_until = None

    # At closing time the buzzer keeps beeping while ANY desk is occupied or has items on it.
    # It only stops when the desk really clears, or staff press "Reset to empty" for that desk.
    if not closing:   # NO CLUE
        all_clear = False

    # One buzzer for all desks
    drive_buzzer(buzz)

    # Answer the dashboard page
    serve(closing)  #FOR GUI

    # After closing, once every desk is clear, say so once (the program keeps running for the dashboard)
    #PRINTING THE MESSAGE HTAT IT IS CLOSING TIME, AND LIBARY IS EMPTY
    if closing and not anyone_left:
        if not closed_msg:
            print("Library Closed. Thank You.")
            closed_msg = True
    else:
        closed_msg = False

    # Print one status line every 0.5 s
    #AFTER EVERY 500ms IT CHECKS AND PRINTS STATUS
    if time.ticks_diff(now, last_print) >= 500:       #TAKES TIME DIFFERENCE BETWEEN NOW AND LAST PRINT
                                                       #RN WHATEVER TIME IT IS, CHECK DIFFERENCE BETWEEN TIEM RN AND LASTED PRINTED TIME, IF ITS GREATER THAN OUR THRESHOLD TIME JAB CHECK KARNA SO IT CHECKS THE STATUS AND PRITNS STATUS OF DESK 
        print(" | ".join(status), "| D1 FSR:", desks[0].last_val)
        last_print = now
    time.sleep_ms(50)