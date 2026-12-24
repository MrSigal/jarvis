"""Build server only: a colourful full-screen 'desktop' behind Sigi while the workflow photographs him.
The button position must match TARGET in sigi/demo.py."""
import tkinter as tk

BUTTON = (0.60, 0.56, 0.17, 0.075)         # x, y, w, h as parts of the screen

root = tk.Tk()
root.overrideredirect(True)
W, H = root.winfo_screenwidth(), root.winfo_screenheight()
root.geometry(f"{W}x{H}+0+0")
c = tk.Canvas(root, width=W, height=H, highlightthickness=0, bg="#eef2f6")
c.pack()

for y in range(0, H, 4):                   # evening sky
    t = y / H
    c.create_rectangle(0, y, W, y + 4, width=0,
                       fill="#%02x%02x%02x" % (int(40 + 205 * t), int(90 + 80 * t), int(170 - 40 * t)))
for i, col in enumerate(("#ffd166", "#06d6a0", "#ef476f", "#118ab2", "#f78c6b", "#8338ec")):
    x = W * (0.03 + i * 0.16)
    c.create_oval(x, H * 0.02 + (i % 2) * 50, x + W * 0.13, H * 0.02 + (i % 2) * 50 + W * 0.13, fill=col, width=0)

x0, y0, x1, y1 = W * 0.12, H * 0.30, W * 0.88, H * 0.92       # a window with something to point at
c.create_rectangle(x0, y0, x1, y1, fill="#ffffff", outline="#c9d2dc")
c.create_rectangle(x0, y0, x1, y0 + 38, fill="#e6ebf1", width=0)
c.create_text((x0 + x1) / 2, y0 + 19, text="טיסות לרומא", font=("Segoe UI", 13, "bold"), fill="#223")
for r, line in enumerate(("יום חמישי 07:10   תל אביב, רומא", "יום שישי 13:45   תל אביב, רומא", "מוצאי שבת 22:30   תל אביב, רומא")):
    y = y0 + 70 + r * 36
    c.create_text(x1 - 30, y, text=line, anchor="e", font=("Segoe UI", 12), fill="#334")
    c.create_line(x0 + 20, y + 18, x1 - 20, y + 18, fill="#e2e7ee")
bx, by, bw, bh = BUTTON
c.create_rectangle(W * bx, H * by, W * (bx + bw), H * (by + bh), fill="#1a73e8", width=0)
c.create_text(W * (bx + bw / 2), H * (by + bh / 2), text="הזמנה", font=("Segoe UI", 14, "bold"), fill="#ffffff")
root.attributes("-topmost", True)          # above the runner's own console, then an ordinary window below Sigi
root.after(700, lambda: root.attributes("-topmost", False))
root.after(240_000, root.destroy)
root.mainloop()
