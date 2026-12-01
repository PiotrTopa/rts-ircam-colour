#!/usr/bin/env python3
"""Live focus helper: serves every UVC camera named on the command line as MJPEG in a web page,
with a sharpness number per camera (the JPEG frame size: a sharper image compresses worse).

  python3 focus_preview.py /dev/video2 /dev/video4      # then open http://<this-host>:8713/

Needs ffmpeg. No decoding is done: the camera's own MJPEG frames are relayed.
"""
import json, subprocess, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT, SIZE, RELAY_EVERY = 8713, "1920x1080", 3

class Cam:
    def __init__(self, dev):
        self.dev, self.frame, self.n, self.score, self.best = dev, None, 0, 0.0, 0.0
        self.cv = threading.Condition()
        threading.Thread(target=self.run, daemon=True).start()
    def run(self):
        while True:
            p = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-f", "v4l2", "-input_format", "mjpeg",
                                  "-video_size", SIZE, "-i", self.dev, "-c", "copy", "-f", "mpjpeg", "pipe:1"],
                                 stdout=subprocess.PIPE)
            try:
                while True:
                    line = p.stdout.readline()
                    if not line:
                        break
                    if line.lower().startswith(b"content-length:"):
                        size = int(line.split(b":")[1])
                        p.stdout.readline()
                        data = p.stdout.read(size)
                        with self.cv:
                            self.frame, self.n = data, self.n + 1
                            self.score = 0.8 * self.score + 0.2 * size / 1024 if self.score else size / 1024
                            self.best = max(self.best, self.score)
                            self.cv.notify_all()
            finally:
                p.kill()
            time.sleep(1)

PAGE = """<!doctype html><meta name=viewport content="width=device-width,initial-scale=1">
<title>focus</title><style>body{background:#111;color:#eee;font:16px sans-serif;margin:8px}
img{width:100%%;display:block}.s{font:bold 34px monospace}.c{margin-bottom:14px}button{font-size:16px}</style>
%s<button onclick="fetch('/reset')">reset best</button>
<p>Turn the lens until the number is as high as it gets. Keep the camera and the scene still while turning.</p>
<script>setInterval(async()=>{const s=await (await fetch('/stat')).json();
s.forEach((c,i)=>{document.getElementById('s'+i).textContent=c.score.toFixed(0)+'  (best '+c.best.toFixed(0)+')';
document.getElementById('s'+i).style.color=c.score>=0.97*c.best?'#5f5':'#fa5'})},300)</script>"""

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        if self.path == "/":
            body = (PAGE % "".join('<div class=c><div>%s <span class=s id=s%d></span></div><img src="/cam%d.mjpg"></div>'
                                   % (c.dev, i, i) for i, c in enumerate(cams))).encode()
            self.send_response(200); self.send_header("Content-Type", "text/html"); self.end_headers(); self.wfile.write(body)
        elif self.path == "/stat":
            body = json.dumps([{"dev": c.dev, "score": c.score, "best": c.best} for c in cams]).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(body)
        elif self.path == "/reset":
            for c in cams: c.best = 0.0
            self.send_response(204); self.end_headers()
        elif self.path.startswith("/cam"):
            c = cams[int(self.path[4:].split(".")[0])]
            self.send_response(200); self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=f"); self.end_headers()
            last = 0
            try:
                while True:
                    with c.cv:
                        c.cv.wait_for(lambda: c.n >= last + RELAY_EVERY, timeout=5)
                        data, last = c.frame, c.n
                    if data:
                        self.wfile.write(b"--f\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(data) + data + b"\r\n")
            except (BrokenPipeError, ConnectionResetError):
                pass
        else:
            self.send_response(404); self.end_headers()

cams = [Cam(d) for d in sys.argv[1:]]
ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
