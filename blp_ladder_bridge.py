import json
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import blpapi

# ======================================
# 1. CONFIGURATION
# ======================================
BBG_HOST = "localhost"
BBG_PORT = 8194

HTTP_HOST = "127.0.0.1"
HTTP_PORT = 5000

UNDERLYING_TICKER = "COH7 Comdty"
CALL_PREFIX = "COH7C"
PUT_PREFIX = "COH7P"

# Generic 1st-12th month ICE Brent futures curve
FUTURES_CURVE_TICKERS = [f"CO{i} Comdty" for i in range(1, 13)]

# Configure the strikes you want on the ladder (includes 99 from your original script)
STRIKES = [90, 92, 94, 95, 96, 97, 98, 99, 100, 101, 102, 104, 106, 108]

FIELDS = [
    "PX_LAST",
    "PX_BID",
    "PX_ASK",
    "IVOL_MID",
]


# ======================================
# 2. BLOOMBERG FETCH LOGIC
# ======================================
def fetch_bloomberg_ladder():
    options = blpapi.SessionOptions()
    options.setServerHost(BBG_HOST)
    options.setServerPort(BBG_PORT)

    session = blpapi.Session(options)
    if not session.start():
        raise RuntimeError(f"Cannot connect to Bloomberg Terminal at {BBG_HOST}:{BBG_PORT}")

    try:
        if not session.openService("//blp/refdata"):
            raise RuntimeError("Cannot open //blp/refdata service")

        service = session.getService("//blp/refdata")
        request = service.createRequest("ReferenceDataRequest")

        # Build list of securities: underlying + futures curve + Calls + Puts for each strike
        securities = [UNDERLYING_TICKER] + FUTURES_CURVE_TICKERS
        for strike in STRIKES:
            strike_str = f"{strike:g}"
            securities.append(f"{CALL_PREFIX} {strike_str} Comdty")
            securities.append(f"{PUT_PREFIX} {strike_str} Comdty")

        sec_elem = request.getElement("securities")
        for sec in securities:
            sec_elem.appendValue(sec)

        fld_elem = request.getElement("fields")
        for fld in FIELDS:
            fld_elem.appendValue(fld)

        session.sendRequest(request)

        raw_data = {}
        errors = []

        while True:
            event = session.nextEvent(5000)

            for msg in event:
                if msg.hasElement("responseError"):
                    errors.append(str(msg.getElement("responseError")))

                if msg.hasElement("securityData"):
                    sec_data_array = msg.getElement("securityData")
                    for i in range(sec_data_array.numValues()):
                        item = sec_data_array.getValueAsElement(i)
                        ticker = item.getElementAsString("security")

                        row = {}
                        if item.hasElement("fieldData"):
                            field_data = item.getElement("fieldData")
                            for fld in FIELDS:
                                row[fld] = (
                                    field_data.getElementAsFloat(fld)
                                    if field_data.hasElement(fld)
                                    else None
                                )
                        raw_data[ticker] = row

            if event.eventType() == blpapi.Event.RESPONSE:
                break

        # Format into the structure expected by brent_option_ladder.html
        underlying_row = raw_data.get(UNDERLYING_TICKER, {})
        underlying_px = underlying_row.get("PX_LAST")

        ladder_rows = []
        for strike in STRIKES:
            strike_str = f"{strike:g}"
            call_ticker = f"{CALL_PREFIX} {strike_str} Comdty"
            put_ticker = f"{PUT_PREFIX} {strike_str} Comdty"

            c_data = raw_data.get(call_ticker, {})
            p_data = raw_data.get(put_ticker, {})

            ladder_rows.append({
                "strike": float(strike),
                "call": {
                    "ticker": call_ticker,
                    "PX_BID": c_data.get("PX_BID"),
                    "PX_ASK": c_data.get("PX_ASK"),
                    "PX_LAST": c_data.get("PX_LAST"),
                    "IVOL_MID": c_data.get("IVOL_MID"),
                },
                "put": {
                    "ticker": put_ticker,
                    "PX_BID": p_data.get("PX_BID"),
                    "PX_ASK": p_data.get("PX_ASK"),
                    "PX_LAST": p_data.get("PX_LAST"),
                    "IVOL_MID": p_data.get("IVOL_MID"),
                },
            })

        futures_curve = []
        for idx, fut_ticker in enumerate(FUTURES_CURVE_TICKERS, start=1):
            f_data = raw_data.get(fut_ticker, {})
            futures_curve.append({
                "contract": fut_ticker,
                "label": f"M{idx}",
                "PX_LAST": f_data.get("PX_LAST"),
                "PX_BID": f_data.get("PX_BID"),
                "PX_ASK": f_data.get("PX_ASK"),
            })

        return {
            "underlying": {
                "ticker": UNDERLYING_TICKER,
                "price": underlying_px,
            },
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "errors": errors,
            "futures_curve": futures_curve,
            "rows": ladder_rows,
        }

    finally:
        session.stop()


# ======================================
# 3. LOCAL HTTP SERVER (WITH CORS)
# ======================================
class LadderRequestHandler(BaseHTTPRequestHandler):
    def _set_cors_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        # Required by Chrome/Edge when a local or HTTPS page calls 127.0.0.1
        self.send_header("Access-Control-Allow-Private-Network", "true")

    def do_OPTIONS(self):
        self.send_response(204)
        self._set_cors_headers()
        self.end_headers()

    def do_GET(self):
        if self.path.rstrip("/") == "/api/ladder":
            try:
                payload = fetch_bloomberg_ladder()
                body = json.dumps(payload, indent=2).encode("utf-8")

                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self._set_cors_headers()
                self.end_headers()
                self.wfile.write(body)
            except Exception as exc:
                error_body = json.dumps({"error": str(exc)}).encode("utf-8")
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self._set_cors_headers()
                self.end_headers()
                self.wfile.write(error_body)
        elif self.path.rstrip("/") == "/health":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self._set_cors_headers()
            self.end_headers()
            self.wfile.write(b'{"status": "ok"}')
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        print(f"[{datetime.now().strftime('%H:%M:%S')}] {self.address_string()} - {format % args}")


if __name__ == "__main__":
    server = ThreadingHTTPServer((HTTP_HOST, HTTP_PORT), LadderRequestHandler)
    print(f"Bloomberg Option Ladder Bridge running at http://{HTTP_HOST}:{HTTP_PORT}/api/ladder")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down bridge...")
        server.server_close()
        