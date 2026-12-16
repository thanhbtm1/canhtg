from http.server import BaseHTTPRequestHandler, HTTPServer
import subprocess
import time

PORT = 8080
TAP_X = 540
TAP_Y = 2105

def get_devices():
    out = subprocess.check_output(["adb", "devices"], text=True)
    return [
        line.strip().split()[0]
        for line in out.strip().splitlines()[1:]
        if len(line.strip().split()) == 2 and line.strip().split()[1] == "device"
    ]

serials = get_devices()
shells = [
    subprocess.Popen(
        ["adb", "-s", s, "shell"],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL
    )
    for s in serials
]
print(f"📱 Đã mở sẵn đường ống cho {len(shells)} máy:", serials)

class TapHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/tap":
            t0 = time.perf_counter()
            cmd = f"input tap {TAP_X} {TAP_Y}\n".encode()
            for p in shells:
                if p.stdin:
                    p.stdin.write(cmd)
                    p.stdin.flush()
            dt = (time.perf_counter() - t0) * 1000
            print(f"Đã bơm lệnh cho {len(shells)} máy trong {dt:.2f}ms")

            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"OK")

    def log_message(self, format, *args):
        pass # Tắt log rác của HTTP server để đỡ tốn thời gian in console

print(f"🚀 Server HTTP sẵn sàng tại http://127.0.0.1:{PORT}")
HTTPServer(("127.0.0.1", PORT), TapHandler).serve_forever()
