import json
import os
import re
import tempfile
import time
import tkinter as tk

EMOJI_PATTERN = r'[\U00010000-\U0010FFFF\u2600-\u27BF\u1F300-\u1F9FF]'

# gui.py と同じ階層にある avatar フォルダへビートJSONを書き出す
AVATAR_DIR = os.path.abspath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "avatar")
)
_LAST_BEAT_WRITE = {"tsumugi": 0.0, "pois": 0.0}


def emit_avatar_beat(speaker: str, duration_ms: int = 2600, stop: bool = False, min_interval: float = 0.14):
    """speaker: 'tsumugi' または 'pois'。発話長や停止をビートJSONへ反映する"""
    key = "pois" if str(speaker).lower() == "pois" else "tsumugi"
    now = time.monotonic()
    if not stop and (now - _LAST_BEAT_WRITE[key] < min_interval):
        return
    _LAST_BEAT_WRITE[key] = now

    os.makedirs(AVATAR_DIR, exist_ok=True)
    target_path = os.path.join(AVATAR_DIR, f"beat_{key}.json")
    payload = {
        "ts": time.time(),
        "duration_ms": 0 if stop else max(400, int(duration_ms)),
        "stop": bool(stop),
    }

    fd, tmp_path = tempfile.mkstemp(dir=AVATAR_DIR, suffix=".json.tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        os.replace(tmp_path, target_path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass


def smart_wrap(text, max_len=32):
    """
    窮屈にならないよう32文字前後を目安に、読みやすい自然な位置で折り返す関数
    （行頭の「、」などの禁則処理＆不要な途中改行を防ぐバランス調整版）
    """
    initial_lines = []
    for paragraph in text.split("\n"):
        paragraph = paragraph.strip()
        while len(paragraph) > max_len:
            if len(paragraph) <= max_len + 6:
                break

            substr = paragraph[:max_len]
            split_pos = -1

            m = list(re.finditer(r'、', substr))
            if m and m[-1].end() >= 12:
                split_pos = m[-1].end()
            else:
                m_sub = list(re.finditer(r'(ですが|なので|だから|けれど|だけど|について|として|からは|までは|から|まで|けど|たら|なら|ので|が|を|に|で|は|と|も|ね|よ|て|[ !？!?])', substr))
                valid_matches = [match for match in m_sub if match.end() >= 14]
                if valid_matches:
                    split_pos = valid_matches[-1].end()

            if split_pos == -1:
                split_pos = max_len

            initial_lines.append(paragraph[:split_pos])
            paragraph = paragraph[split_pos:].lstrip()

        if paragraph:
            initial_lines.append(paragraph)

    # 禁則処理（行頭の「、」チェックと結合）
    final_lines = []
    for line in initial_lines:
        line = line.strip()
        if not line:
            continue
        if line.startswith("、") and final_lines:
            final_lines[-1] += line
        else:
            final_lines.append(line)

    return "\n".join(final_lines)


class BubbleSubtitleWindow:
    def __init__(self):
        try:
            self.root = tk.Tk()
            self.root.title("音ポイス × 春日部つむぎ フキダシ専用GUI")
            self.root.attributes("-topmost", True)

            self.bg_color = "#00FF00"
            self.root.configure(bg=self.bg_color)
            try:
                self.root.wm_attributes("-transparentcolor", self.bg_color)
            except Exception:
                pass

            self.root.resizable(False, False)

            self.cw, self.ch = 1280, 720
            self.root.geometry(f"{self.cw}x{self.ch}+0+0")
            self.root.protocol("WM_DELETE_WINDOW", self.on_close)

            self.canvas = tk.Canvas(self.root, bg=self.bg_color, highlightthickness=0, bd=0)
            self.canvas.pack(expand=True, fill="both")

            self.pois_text, self.tsumugi_text = "", ""

            self.pois_lines = []
            self.pois_page_idx = 0
            self.pois_timer_id = None
            self.pois_stop_timer_id = None
            self.pois_end_monotonic = 0.0

            self.tsu_lines = []
            self.tsu_page_idx = 0
            self.tsu_timer_id = None
            try:
                emit_avatar_beat("pois", stop=True, min_interval=0.0)
                emit_avatar_beat("tsumugi", stop=True, min_interval=0.0)
            except Exception:
                pass
            
            self.redraw()
        except Exception as e:
            print(f"【GUI初期化エラー】: {e}")

    def draw_tail_rrect_left(self, x1, y1, x2, y2, r=10, **kw):
        """左側に『とがり（しっぽ）』がある音ポイス用のフキダシ形状作成関数"""
        pts = [
            x1+r,y1, x2-r,y1, x2,y1, x2,y1+r, x2,y2-r, x2,y2, x2-r,y2, x1+r,y2,
            x1,y2, x1,y2-r,
            x1 - 12, (y1 + y2) // 2 + 5,
            x1, (y1 + y2) // 2 - 5,
            x1, y1+r, x1, y1
        ]
        return self.canvas.create_polygon(pts, smooth=True, **kw)

    def draw_tail_rrect_right(self, x1, y1, x2, y2, r=10, **kw):
        """右側に『とがり（しっぽ）』があるつむぎ用のフキダシ形状作成関数"""
        pts = [
            x1+r,y1, x2-r,y1, x2,y1, x2,y1+r,
            x2, (y1 + y2) // 2 - 5,
            x2 + 12, (y1 + y2) // 2 + 5,
            x2, (y1 + y2) // 2 + 15,
            x2, y2-r, x2, y2, x2-r,y2, x1+r,y2, x1,y2, x1,y2-r, x1,y1+r, x1,y1
        ]
        return self.canvas.create_polygon(pts, smooth=True, **kw)

    def redraw(self):
        try:
            self.canvas.delete("all")

            # 1. 上段：音ポイスのフキダシ（表示上も最大2行に制限）
            if self.pois_lines:
                start_idx = self.pois_page_idx * 2
                current_chunk = self.pois_lines[start_idx:start_idx + 2][:2]
                p_text = "\n".join(line[:32] for line in current_chunk)

                bx1, by1, bx2, by2 = 250, 515, 1030, 615
                self.draw_tail_rrect_left(bx1, by1, bx2, by2, r=10, fill="#FFF9C4", outline="#F48FB1", width=2)
                self.canvas.create_text(
                    bx1 + 18, by1 + 12,
                    text=p_text,
                    fill="#000000",
                    font=("Yu Gothic UI", 17, "bold"),
                    anchor="nw",
                    justify="left",
                    width=bx2 - bx1 - 36,
                )

            # 2. 下段：春日部つむぎのフキダシ（表示上も最大2行に制限）
            if self.tsu_lines:
                start_idx = self.tsu_page_idx * 2
                current_chunk = self.tsu_lines[start_idx:start_idx + 2][:2]
                t_text = "\n".join(line[:30] for line in current_chunk)

                tx1, ty1, tx2, ty2 = 250, 622, 1030, 718
                self.draw_tail_rrect_right(tx1, ty1, tx2, ty2, r=10, fill="#E0F7FA", outline="#00ACC1", width=2)
                self.canvas.create_text(
                    tx2 - 18, ty1 + 12,
                    text=t_text,
                    fill="#000000",
                    font=("Yu Gothic UI", 17, "bold"),
                    anchor="ne",
                    justify="right",
                    width=tx2 - tx1 - 36,
                )

        except Exception as e:
            print(f"【描画エラー】: {e}")

    def _estimate_pois_duration_ms(self):
        if not self.pois_lines:
            return 0
        total_ms = 0
        for i in range(0, len(self.pois_lines), 2):
            chunk = "\n".join(self.pois_lines[i:i + 2])
            total_ms += max(2000, len(chunk) * 110)
        return total_ms + 800

    def _schedule_pois_stop(self, duration_ms: int):
        if self.pois_stop_timer_id:
            self.root.after_cancel(self.pois_stop_timer_id)
            self.pois_stop_timer_id = None
        if duration_ms > 0:
            def _stop():
                self.pois_stop_timer_id = None
                emit_avatar_beat("pois", stop=True)
            self.pois_stop_timer_id = self.root.after(duration_ms, _stop)

    def update_pois_text(self, text):
        def _apply():
            self.pois_text = text.strip()
            wrapped = smart_wrap(self.pois_text, max_len=32)
            self.pois_lines = [l.strip() for l in wrapped.split("\n") if l.strip()]
            self.pois_page_idx = 0

            if self.pois_timer_id:
                self.root.after_cancel(self.pois_timer_id)
                self.pois_timer_id = None
            if self.pois_stop_timer_id:
                self.root.after_cancel(self.pois_stop_timer_id)
                self.pois_stop_timer_id = None

            self.redraw()
            if self.pois_text:
                dur_ms = self._estimate_pois_duration_ms()
                emit_avatar_beat("pois", duration_ms=dur_ms, min_interval=0.0)
                self._schedule_pois_stop(dur_ms)
                self.pois_end_monotonic = time.monotonic() + (dur_ms / 1000.0)
            else:
                emit_avatar_beat("pois", stop=True)
            self._schedule_pois_paging()
        self.root.after(0, _apply)

    def _schedule_pois_paging(self):
        if len(self.pois_lines) > 2 and (self.pois_page_idx + 1) * 2 < len(self.pois_lines):
            current_chunk = "\n".join(self.pois_lines[self.pois_page_idx * 2 : (self.pois_page_idx + 1) * 2])
            delay_ms = max(2000, len(current_chunk) * 110)

            def _next():
                self.pois_page_idx += 1
                self.redraw()
                self._schedule_pois_paging()

            self.pois_timer_id = self.root.after(delay_ms, _next)

    def update_tsumugi_text(self, text):
        def _apply():
            self.tsumugi_text = text.strip()
            limit_len = 24 if re.search(EMOJI_PATTERN, self.tsumugi_text) else 30
            wrapped = smart_wrap(self.tsumugi_text, max_len=limit_len)
            self.tsu_lines = [l.strip() for l in wrapped.split("\n") if l.strip()]
            self.tsu_page_idx = 0

            if self.tsu_timer_id:
                self.root.after_cancel(self.tsu_timer_id)
                self.tsu_timer_id = None

            self.redraw()
            self._schedule_tsu_paging()
        self.root.after(0, _apply)

    def _schedule_tsu_paging(self):
        if len(self.tsu_lines) > 2 and (self.tsu_page_idx + 1) * 2 < len(self.tsu_lines):
            current_chunk = "\n".join(self.tsu_lines[self.tsu_page_idx * 2 : (self.tsu_page_idx + 1) * 2])
            delay_ms = max(2000, len(current_chunk) * 110)

            def _next():
                self.tsu_page_idx += 1
                self.redraw()
                self._schedule_tsu_paging()

            self.tsu_timer_id = self.root.after(delay_ms, _next)

    def clear_text(self):
        def _apply():
            self.pois_text, self.tsumugi_text = "", ""
            self.pois_lines, self.tsu_lines = [], []
            self.pois_end_monotonic = 0.0
            if self.pois_timer_id:
                self.root.after_cancel(self.pois_timer_id)
            if self.tsu_timer_id:
                self.root.after_cancel(self.tsu_timer_id)
            if self.pois_stop_timer_id:
                self.root.after_cancel(self.pois_stop_timer_id)
                self.pois_stop_timer_id = None
            emit_avatar_beat("pois", stop=True)
            emit_avatar_beat("tsumugi", stop=True)
            self.redraw()
        self.root.after(0, _apply)

    def on_close(self):
        print("\n [👋 つむぎシステム終了]")
        for c in range(4):
            fn = f"temp_stream_{c}.wav"
            if os.path.exists(fn):
                try:
                    os.remove(fn)
                except Exception:
                    pass
        try:
            emit_avatar_beat("pois", stop=True)
            emit_avatar_beat("tsumugi", stop=True)
        except Exception:
            pass
        self.root.destroy()
        os._exit(0)

    def run(self):
        if hasattr(self, "root"):
            self.root.mainloop()

    def get_pois_remaining_sec(self, cap_sec: float = 2.5) -> float:
        remain = self.pois_end_monotonic - time.monotonic()
        if remain <= 0.0:
            return 0.0
        return min(remain, cap_sec)
