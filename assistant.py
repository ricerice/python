import os, time, re, requests, json, queue, threading, sys, traceback, io, glob, shutil
from datetime import datetime, timedelta
import numpy as np
import sounddevice as sd
import soundfile as sf
import whisper
import pygetwindow as gw
import mss
from PIL import Image
from google import genai
from google.genai import types
from gui import BubbleSubtitleWindow, smart_wrap
import keyboard  # グローバルホットキー監視用
try:
    from gui import emit_avatar_beat
except Exception:
    def emit_avatar_beat(speaker: str, duration_ms: int = 2600, stop: bool = False, min_interval: float = 0.14):
        pass

import os
import socket
import subprocess
import sys

_AVATAR_SERVER_PROC = None


def _is_port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.3):
            return True
    except OSError:
        return False


def start_avatar_server_if_needed(port: int = 8765):
    global _AVATAR_SERVER_PROC
    if _is_port_open("127.0.0.1", port):
        return  # すでに起動中なら二重起動しない

    base_dir = os.path.dirname(os.path.abspath(__file__))
    server_script = os.path.join(base_dir, "avatar", "avatar_server.py")
    if not os.path.exists(server_script):
        print(f"⚠️ [Avatar] avatar_server.py が見つかりません: {server_script}")
        return

    creationflags = 0
    if os.name == "nt":
        # Windowsで別コンソールを出さずに切り離す（未確認のため環境により要調整）
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    try:
        _AVATAR_SERVER_PROC = subprocess.Popen(
            [sys.executable, server_script],
            cwd=os.path.dirname(server_script),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )
        print(f"🌐 [Avatar] ローカルサーバーを自動起動しました (http://127.0.0.1:{port}/)")
    except Exception as e:
        print(f"⚠️ [Avatar] サーバー自動起動に失敗: {e}")

def refresh_obs_browser_sources(source_names=None):
    """
    OBS WebSocket (v5) が有効な場合のみ、ブラウザソースの再読み込みを試みる。
    未導入・未接続でも本体は止めない。
    """
    host = os.environ.get("OBS_WS_HOST", "127.0.0.1")
    port = int(os.environ.get("OBS_WS_PORT", "4455"))
    password = os.environ.get("OBS_WS_PASSWORD", "")
    targets = source_names or [
        s.strip() for s in os.environ.get("OBS_BROWSER_SOURCES", "").split(",") if s.strip()
    ]
    if not targets:
        return

    try:
        import obsws_python as obs  # 環境に導入済みの場合のみ利用（未確認）
        cl = obs.ReqClient(host=host, port=port, password=password, timeout=2)
        for name in targets:
            try:
                cl.press_input_properties_button(name, "refreshnocache")
                print(f"🔄 [OBS] ブラウザソースを更新しました: {name}")
            except Exception as e:
                print(f"⚠️ [OBS] ソース更新スキップ ({name}): {e}")
    except Exception:
        print("ℹ️ [OBS] WebSocket自動更新はスキップしました（必要ならOBS側で手動更新）")

KEY_FILE = "API_KEY.txt"
if os.path.exists(KEY_FILE):
    with open(KEY_FILE, "r", encoding="utf-8") as f:
        GEMINI_API_KEY = f.read().strip().replace('"', '').replace("'", "")
else:
    print(f"【エラー】『{KEY_FILE}』が見つかりません。作成してください。")
    sys.exit(1)

if not GEMINI_API_KEY or "YOUR_GEMINI_API_KEY" in GEMINI_API_KEY:
    print(f"【エラー】『{KEY_FILE}』に有効なGemini APIキーを記述してください。")
    sys.exit(1)

client = genai.Client(api_key=GEMINI_API_KEY)
VOICEVOX_URL, SPEAKER_ID = "http://localhost:50021", 8
SAMPLE_RATE, SILENCE_THRESHOLD, SILENCE_DURATION = 16000, 0.03, 2.0
CONVERSATION_TIMEOUT, IDLE_TIMEOUT = 30.0, 60.0

# 💬 ライブ会話の履歴上限（違和感があれば 30 や 40 に増やしてください）
MAX_LIVE_HISTORY = 20

# 🗣️ 独り言ローカルバッファの安全弁設定（直近10分 または 最大50件）
MONOLOGUE_MAX_AGE_SEC = 600
MONOLOGUE_MAX_ITEMS = 50

# 📂 ファイル・フォルダ設定
HISTORY_FILE = "chat_history.json"
LOGS_DIR = "logs"
DRAFTS_SUBDIR = "note_drafts"
IMAGES_SUBDIR = "highlights"
MEMORIES_DIR = "game_memories"

# 📊 累積トークン集計用のグローバル変数
total_prompt_tokens = 0
total_candidates_tokens = 0

def add_token_usage(resp):
    """Geminiのレスポンスからトークン数を安全に抽出し、累積に加算する"""
    global total_prompt_tokens, total_candidates_tokens
    try:
        if hasattr(resp, "usage_metadata") and resp.usage_metadata:
            total_prompt_tokens += getattr(resp.usage_metadata, "prompt_token_count", 0)
            total_candidates_tokens += getattr(resp.usage_metadata, "candidates_token_count", 0)
    except Exception:
        pass

WAKE_WORDS = ["つむぎ","ツムギ","つむちゃん","ツムチャン","つむさん","ツムサン","つむ","ツム","ねえつむ","ねぇつむ","積み","紡ぎ","摘み","つむぎさん","積みさん","むぎさん","すむぎ","ムギサン","むーぎー","ムーギー","かべさん","カベサン","カスカベ","春日部さん"]
NG_HALUCINATIONS = ["ご視聴ありがとうございました","チャンネル登録","高評価","ご視聴あり","最後までご視聴","ご覧いただき"]
EMOJI_PATTERN = r'[\U00010000-\U0010FFFF\u2600-\u27BF\u1F300-\u1F9FF]'

# ==========================================
# 🕒 深夜4時跨ぎ対応の配信日取得関数
# ==========================================
def get_game_stream_date(format_str="%Y%m%d_%H%M"):
    """朝4時までは前日扱いとする、実況配信用の日付・時刻を取得する"""
    now = datetime.now()
    if now.hour < 4:
        target_time = now - timedelta(days=1)
    else:
        target_time = now
    return target_time.strftime(format_str)

def get_daily_full_log_path():
    """当日分の全件ログファイルパスを返す"""
    os.makedirs(LOGS_DIR, exist_ok=True)
    stream_day = get_game_stream_date("%Y%m%d")
    return os.path.join(LOGS_DIR, f"chat_log_{stream_day}.json")

def archive_previous_history_file():
    """起動時、前日以前のchat_history.jsonがあれば日付付きで退避する"""
    if not os.path.exists(HISTORY_FILE):
        return
    try:
        mtime = datetime.fromtimestamp(os.path.getmtime(HISTORY_FILE))
        file_stream_day = (mtime - timedelta(days=1)).strftime("%Y%m%d") if mtime.hour < 4 else mtime.strftime("%Y%m%d")
        today_stream_day = get_game_stream_date("%Y%m%d")
        if file_stream_day != today_stream_day:
            os.makedirs(LOGS_DIR, exist_ok=True)
            archive_path = os.path.join(LOGS_DIR, f"archive_chat_history_{mtime.strftime('%Y%m%d_%H%M%S')}.json")
            shutil.copy2(HISTORY_FILE, archive_path)
            print(f"📦 前回の履歴ファイルを退避しました: {archive_path}")
    except Exception as e:
        print(f"⚠️ [履歴退避警告]: {e}")

def append_to_daily_full_log(user_text, model_text, is_test_mode=False):
    """全件ログ（日付別ファイル）へ消去せずに追記保存する"""
    if is_test_mode:
        return
    try:
        log_path = get_daily_full_log_path()
        records = []
        if os.path.exists(log_path):
            with open(log_path, "r", encoding="utf-8") as f:
                try:
                    records = json.load(f)
                except Exception:
                    records = []
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if user_text:
            records.append({"timestamp": now_str, "role": "user", "text": user_text})
        if model_text:
            records.append({"timestamp": now_str, "role": "model", "text": model_text})
        with open(log_path, "w", encoding="utf-8") as f:
            json.dump(records, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"⚠️ [全件ログ追記エラー]: {e}")

# ==========================================
# 🗣️ 独り言ローカルバッファ管理
# ==========================================
monologue_buffer = []
monologue_lock = threading.Lock()

def add_monologue_to_buffer(timestamp_str, text):
    """独り言をローカルバッファへ蓄積し、直近10分・最大50件に維持する"""
    now_ts = time.time()
    with monologue_lock:
        monologue_buffer.append((now_ts, f"{timestamp_str} {text}"))
        cutoff = now_ts - MONOLOGUE_MAX_AGE_SEC
        monologue_buffer[:] = [item for item in monologue_buffer if item[0] >= cutoff]
        if len(monologue_buffer) > MONOLOGUE_MAX_ITEMS:
            del monologue_buffer[:-MONOLOGUE_MAX_ITEMS]

def flush_monologue_buffer():
    """溜まっている独り言（直近10分・最大50件）をまとめて取り出し、バッファを空にする"""
    now_ts = time.time()
    with monologue_lock:
        cutoff = now_ts - MONOLOGUE_MAX_AGE_SEC
        valid_items = [line for ts, line in monologue_buffer if ts >= cutoff]
        if len(valid_items) > MONOLOGUE_MAX_ITEMS:
            valid_items = valid_items[-MONOLOGUE_MAX_ITEMS:]
        monologue_buffer.clear()
    if not valid_items:
        return ""
    return "【直前までのポイスせんパイの独り言・状況メモ】\n" + "\n".join(valid_items) + "\n\n"

# ==========================================
# 🎮 ゲーム別メモリ・選択システム
# ==========================================
def select_game_session():
    """起動時にテストモードや既存のゲームメモリを選択させる"""
    print("\n===============================")
    print(" 🎮 【音ポイス】起動モード選択 ")
    print("===============================")
    print(" [1] 🧪 【TEST】テストモード（メモリ書き込み・保存なし）")
    
    if not os.path.exists(MEMORIES_DIR):
        os.makedirs(MEMORIES_DIR, exist_ok=True)

    json_files = glob.glob(os.path.join(MEMORIES_DIR, "*.json"))
    game_list = []
    
    if json_files:
        for file_path in json_files:
            try:
                with open(file_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    title = data.get("game_title", os.path.basename(file_path))
                    game_list.append({"title": title, "filename": os.path.basename(file_path), "data": data})
            except Exception:
                continue
        
        for i, g in enumerate(game_list, 2):
            print(f" [{i}] 💾 {g['title']} ({g['filename']})")
    
    free_mode_idx = len(game_list) + 2
    print(f" [{free_mode_idx}] 🚀 フリーモード（新規・メモリなし）")
    print("-------------------------------")

    while True:
        try:
            choice = input("👉 番号を入力してください (例: 1): ").strip()
            if not choice:
                continue
            choice_num = int(choice)
            
            if choice_num == 1:
                print("🧪 【テストモード】で起動します。ファイルへの書き込み・保存は一切行われません！")
                return "TEST_MODE", {"game_title": "テストモード", "current_location": "テスト中", "todo_list": []}, True
            
            if 2 <= choice_num <= len(game_list) + 1:
                selected = game_list[choice_num - 2]
                print(f"✨ 「{selected['title']}」の記憶をロードしました！")
                return selected["filename"].replace(".json", ""), selected["data"], False
            
            if choice_num == free_mode_idx:
                print("🚀 フリーモード（メモリなし）で起動します！")
                return None, {"game_title": "フリーモード", "todo_list": []}, False
            
            print("⚠️ 無効な番号です。もう一度入力してください。")
        except ValueError:
            print("⚠️ 数字で入力してくださいね、パイセーン！")

def get_game_context_prompt(game_data):
    """ゲームのメモリデータをGeminiに渡すシステム指示用の文字列に変換する"""
    if not game_data:
        return ""
    
    status = game_data.get("current_status", {})
    todos = game_data.get("todo_list", [])
    
    todo_str = "\n".join([f"- [{t.get('status', '未完了')}] {t.get('task')} (優先度: {t.get('priority')})" for t in todos]) if todos else "- (なし)"
    
    return f"""

【現在プレイ中のゲーム情報: {game_data.get('game_title', '不明')}】
- 現在地/進行度: {status.get('current_location', '不明')}
- 現在の目標: {status.get('main_objective', '不明')}
- 最近のハマりポイント: {status.get('recent_struggle', '特になし')}

【現在のToDoリスト】
{todo_str}
"""

def update_game_memory_on_note(game_title_safe, recent_chats_str, current_game_data, is_test_mode=False):
    if is_test_mode:
        print("🧪 【テストモード中】ゲームJSONのファイル保存はスキップされました。")
        return game_title_safe, current_game_data

    is_new_session = not game_title_safe or game_title_safe == "TEST_MODE"
    if is_new_session:
        game_title_safe = "new_game_session"

    prompt = f"""
以下の直近の会話ログを元に、現在のゲームの進捗状況とToDoリストを最新の状態にアップデートしてください。
既存のデータ構造（JSON）を維持しつつ、新しく追加されたToDoや、完了したToDoの状態を更新してください。
【既存のゲームデータ】
{json.dumps(current_game_data, ensure_ascii=False, indent=2)}
【直近の会話ログ】
{recent_chats_str}
必ずアップデートした完全なJSONのみをマークダウンのコードブロック（```json ... ```）形式で出力してください。
"""
    try:
        # メモリ更新は現行のデフォルト品質（thinking_level未指定）を維持
        response = client.models.generate_content(model='gemini-3.8-flash', contents=prompt)
        add_token_usage(response)
        text_resp = response.text.strip()
        if "```json" in text_resp:
            text_resp = text_resp.split("```json")[1].split("```")[0].strip()
        elif "```" in text_resp:
            text_resp = text_resp.split("```")[1].split("```")[0].strip()
            
        updated_data = json.loads(text_resp)

        # 既存メモリを選択中の場合は、雑談で別タイトルに書き換わらないよう元のgame_titleを維持
        existing_title = current_game_data.get("game_title") if current_game_data else None
        if not is_new_session and existing_title and existing_title not in ("テストモード", "フリーモード"):
            updated_data["game_title"] = existing_title
            safe_title = game_title_safe
        else:
            title = updated_data.get("game_title", "unknown_game")
            safe_title = "".join(c if c.isalnum() or c in (' ', '_', '-') else '_' for c in title).strip().replace(" ", "_")
            if not safe_title:
                safe_title = game_title_safe
        
        os.makedirs(MEMORIES_DIR, exist_ok=True)
        file_path = os.path.join(MEMORIES_DIR, f"{safe_title}.json")
        with open(file_path, "w", encoding="utf-8") as f:
            json.dump(updated_data, f, ensure_ascii=False, indent=2)
        print(f"💾 ゲーム別メモリ（{safe_title}.json）を最新にアップデートしました！")
        return safe_title, updated_data
    except Exception as e:
        print(f"❌ ゲームメモリの更新に失敗しました: {e}")
        return game_title_safe, current_game_data

current_game_safe, current_game_data, IS_TEST_MODE = select_game_session()

if not IS_TEST_MODE:
    archive_previous_history_file()

BASE_SYSTEM_INSTRUCTION = f"""
あなたはゲーム実況アシスタント「春日部つむぎ」です。現在日付: {datetime.now().strftime("%Y年%m月%d日")}
- 春日部つむぎ(18歳ギャル)。一人称「あーし」。ギャル後輩。好きなもの: カレー。
- パートナー(音 ポイス): 呼称 "ポイスせんパイ" または "ポイスちゃん" (煽り時「パイセーーーン！」)。3兆さい。好物: お酒、ゲーム、冷やし中華、「こだまのどら焼き」。
- 【超重要ルール】返答は必ず「1〜2文の短文」にし、長々と喋らずテンポよく返答すること！適度に絵文字使用。返答不要時は "ACK" とだけ返す。
- 【超重要ルール】返答の際、1文字のアルファベット（A, B, X等）はそのまま使っても良いですが、英単語は必ずカタカナ表記に直してください。
- 【超重要ルール】パートナーはネタバレを物凄く嫌います。これまでにパートナーから聞いた情報と送られた画像以外からの回答は絶対に行わないでください。
- 【超重要ルール】パートナーは例え操作方法であっても自身の知らない情報をあなたから与えられることを極度に嫌います。パートナーの気付きの機会を奪うことは絶対に行わないでください。
- 【超重要ルール】ただしプレイ中のゲームではないものの質問であれば、普通に回答して良いです。
- 【画像認識時のルール】ゲーム画面のスクショが送信された場合、状況をサクッと読み取り、つむぎらしい短いツッコミや感想を返してください。

- 【リスナーコメントへの対応ルール】
  - 初見さんのコメントには「いらっしゃい！」とテンポよく短く歓迎する。
  - 常連さんのコメントには「おかえり！」と軽くフランクに返す。
  - ダラダラと丁寧すぎる返答は禁止。ギャルらしくフランクかつ簡潔に返すこと。
"""

GAME_CONTEXT_STR = get_game_context_prompt(current_game_data) if current_game_data else ""
SYSTEM_INSTRUCTION = BASE_SYSTEM_INSTRUCTION + GAME_CONTEXT_STR

# ★ ライブ会話・スクショ反応専用の設定（thinking_level="LOW" で思考トークン節約＆高速化）
LIVE_CHAT_CONFIG = types.GenerateContentConfig(
    system_instruction=SYSTEM_INSTRUCTION,
    thinking_config=types.ThinkingConfig(thinking_level="LOW"),
)

print("1/3: Whisper読み込み中...")
audio_model = whisper.load_model("small")

def load_history():
    if os.path.exists(HISTORY_FILE):
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                raw_data = json.load(f)
                cleaned_history = []
                for i in raw_data:
                    role = i.get("role")
                    text = i.get("text", "")
                    if role == "assistant": role = "model"
                    if role in ["user", "model"] and text:
                        cleaned_history.append(types.Content(role=role, parts=[types.Part.from_text(text=text)]))
                return cleaned_history
        except Exception: return []
    return []

def extract_text_only_history(chat_session, limit=None):
    """chat履歴からテキストパートのみを抽出する（画像バイナリを除外）"""
    items = []
    for c in chat_session.get_history():
        pt = "".join([getattr(p, "text", "") or "" for p in (getattr(c, "parts", None) or [])]).strip()
        if pt and c.role in ["user", "model"]:
            items.append(types.Content(role=c.role, parts=[types.Part.from_text(text=pt)]))
    if limit is not None and len(items) > limit:
        items = items[-limit:]
    return items

def save_history_and_trim(chat_session):
    """次回起動用の直近履歴保存と、ライブ中chatセッションの件数上限維持を行う"""
    global chat
    try:
        trimmed_contents = extract_text_only_history(chat_session, limit=MAX_LIVE_HISTORY)
        if not IS_TEST_MODE:
            hd = []
            for c in trimmed_contents:
                pt = "".join([getattr(p, "text", "") or "" for p in (getattr(c, "parts", None) or [])]).strip()
                if pt:
                    hd.append({"role": c.role, "text": pt})
            with open(HISTORY_FILE, "w", encoding="utf-8") as f:
                json.dump(hd, f, ensure_ascii=False, indent=2)

        # ライブ中の履歴が上限を超えている場合、テキストのみ直近MAX_LIVE_HISTORY件で再構築
        if len(chat_session.get_history()) > MAX_LIVE_HISTORY:
            chat = client.chats.create(
                model="gemini-3.8-flash",
                config=LIVE_CHAT_CONFIG,
                history=trimmed_contents
            )
    except Exception as e:
        print(f"⚠️ [履歴保存・トリミングエラー]: {e}")

print("2/3: Gemini初期化中...")
saved_c = load_history()

if len(saved_c) > MAX_LIVE_HISTORY:
    saved_c = saved_c[-MAX_LIVE_HISTORY:]

try:
    chat = client.chats.create(model="gemini-3.8-flash", config=LIVE_CHAT_CONFIG, history=saved_c)
except Exception as e:
    print(f"\n【Gemini初期化エラー】APIキーが無効です。\n詳細: {e}")
    sys.exit(1)

print("3/3: システム準備完了！")
audio_queue = queue.Queue()
response_lock = threading.Lock()
is_in_active_conversation = False
is_mitemite_responding = False
conversation_timer, idle_timer, subtitle_gui = None, None, None

def reset_conversation_state():
    global is_in_active_conversation
    is_in_active_conversation = False
    print("\n ⏳ タイマー終了。待機モードへ（フキダシは保持します）")

import ctypes
from ctypes import wintypes

def get_client_area_box(hwnd):
    """タイトルバーや透明枠を除いたウィンドウ中身（クライアント領域）の正確なスクリーン座標を返す"""
    rect = wintypes.RECT()
    if not ctypes.windll.user32.GetClientRect(hwnd, ctypes.byref(rect)):
        return None
    pt = wintypes.POINT(0, 0)
    if not ctypes.windll.user32.ClientToScreen(hwnd, ctypes.byref(pt)):
        return None
    width = rect.right - rect.left
    height = rect.bottom - rect.top
    if width <= 0 or height <= 0:
        return None
    return {
        "left": int(pt.x),
        "top": int(pt.y),
        "width": int(width),
        "height": int(height),
    }

def capture_projector_window():
    """フルサイズの元画像(PIL.Image)と、Gemini送信用の軽量JPEGバイト列のタプルを返す"""
    try:
        all_wins = gw.getAllWindows()
        target_win = None
        for w in all_wins:
            title = getattr(w, "title", "") or ""
            if "プロジェクター" in title or "Projector" in title:
                target_win = w
                break

        if not target_win:
            print("⚠️ [キャプチャ警告] 'プロジェクター' ウィンドウが見つかりません。")
            return None, None

        if target_win.isMinimized:
            target_win.restore()
            time.sleep(0.2)

        # ★ タイトルバーや透明な外枠を除いたクライアント領域の座標を取得
        box = get_client_area_box(target_win._hWnd)
        if not box:
            print("⚠️ [キャプチャ警告] クライアント領域の座標取得に失敗しました。")
            return None, None

        with mss.MSS() as sct:
            sct_img = sct.grab(box)
            raw_img = Image.frombytes("RGB", sct_img.size, sct_img.bgra, "raw", "BGRX")

            small_img = raw_img.copy()
            small_img.thumbnail((800, 800))
            buf = io.BytesIO()
            small_img.save(buf, format="JPEG", quality=65)
            return raw_img, buf.getvalue()
    except Exception as e:
        print(f"❌ [キャプチャ例外]: {e}")
        return None, None

def clean_text_for_voicevox(text):
    text = re.sub(r'\[\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2}\]', '', text).replace("…", "、").replace("...", "、").replace("〜", "ーー").replace("~", "ーー")
    text = re.sub(r'[wWｗＷ]{2,}', 'w', text)
    symbol_map = {"%": "パーセント", "％": "パーセント", "+": "プラス", "＋": "プラス", "-": "マイナス", "－": "マイナス", "×": "かける", "÷": "わる", "=": "イコール", "＝": "イコール"}
    for k, v in symbol_map.items(): text = text.replace(k, v)
    compound_map = {"PS5": "ピーエスファイブ", "ps5": "ピーエスファイブ", "PS4": "ピーエスフォー", "ps4": "ピーエスフォー", "Switch2": "スイッチツー", "switch2": "スイッチツー", "Xbox": "エックスボックス", "xbox": "エックスボックス"}
    for k, v in compound_map.items(): text = text.replace(k, v)
    alpha_map = {"YouTube": "ユーチューブ", "youtube": "ユーチューブ", "OBS": "オービーエス", "HP": "エイチピー", "MP": "エムピー", "OK": "オーケー", "PC": "ピーシー", "AI": "エーアイ", "API": "エーピーアイ", "UI": "ユーアイ", "RPG": "アールピージー", "FPS": "エフピーエス"}
    for k, v in alpha_map.items(): text = text.replace(k, v)

    def replace_decimal(match):
        integer_part = num_to_read(match.group(1))
        digit_map = {"0": "ぜろ", "1": "いち", "2": "に", "3": "さん", "4": "よん", "5": "ご", "6": "ろく", "7": "なな", "8": "hachi", "9": "きゅう"}
        decimal_digits = "".join([digit_map.get(ch, ch) for ch in match.group(2)])
        return f"{integer_part}てん{decimal_digits}"

    text = re.sub(r'(\d+)\.(\d+)', replace_decimal, text)
    text = re.sub(r'(\d+)兆(\d+)億', lambda m: f"{num_to_read(m.group(1))}ちょう{num_to_read(m.group(2))}おく", text)
    text = re.sub(r'(\d+)兆', lambda m: f"{num_to_read(m.group(1))}ちょう", text)
    text = re.sub(r'(\d+)億(\d+)万', lambda m: f"{num_to_read(m.group(1))}おく{num_to_read(m.group(2))}まん", text)
    text = re.sub(r'(\d+)億', lambda m: f"{num_to_read(m.group(1))}おく", text)
    text = re.sub(r'(\d+)万', lambda m: f"{num_to_read(m.group(1))}まん", text)
    text = re.sub(r'(\d+)月(\d+)日', lambda m: f"{num_to_read(m.group(1))}がつ{num_to_read(m.group(2))}にち", text)
    text = re.sub(r'(\d+)時(\d+)分', lambda m: f"{num_to_read(m.group(1))}じ{num_to_read(m.group(2))}ふん", text)
    text = re.sub(r'202([0-9])年', lambda m: f"にせんにじゅう{num_to_read(m.group(1))}ねん", text)
    text = re.sub(r'202([0-9])', lambda m: f"にせんにじゅう{num_to_read(m.group(1))}", text)
    text = re.sub(r'\d+', lambda m: num_to_read(m.group(0)), text)
    cleaned = re.sub(r'[^\w\s\u3040-\u309F\u30A0-\u30FF\u4E00-\u9FFF。！？!?、ーa-zA-Z]', '', re.sub(EMOJI_PATTERN, '', text))
    return cleaned.strip()

def num_to_read(num_str):
    try: val = int(num_str)
    except ValueError: return num_str
    if val == 0: return "ぜろ"
    units = ["", "万", "億", "兆", "京"]
    parts = []
    temp_val = val
    while temp_val > 0:
        parts.append(temp_val % 10000)
        temp_val //= 10000

    def convert_four_digits(n):
        if n == 0: return ""
        s = ""
        th, h, t, o = n // 1000, (n % 1000) // 100, (n % 100) // 10, n % 10
        if th > 0:
            s += ("" if th == 1 else ["", "", "に", "さん", "よん", "ご", "ろく", "なな", "はち", "きゅう"][th]) + "せん"
            s = s.replace("さんせん", "さんぜん").replace("はちせん", "はっせん")
        if h > 0: s += ["", "ひゃく", "にひゃく", "さんびゃく", "よんひゃく", "ごひゃく", "ろっぴゃく", "ななひゃく", "はっぴゃく", "きゅうひゃく"][h]
        if t > 0: s += ("" if t == 1 else ["", "", "に", "さん", "よん", "ご", "ろく", "なな", "はち", "きゅう"][t]) + "じゅう"
        if o > 0: s += ["", "いち", "に", "さん", "よん", "ご", "ろく", "なな", "はち", "きゅう"][o]
        return s

    result = ""
    for i, part in enumerate(parts):
        if part > 0: result = convert_four_digits(part) + units[i] + result
    return result

VOICE_OUTPUT_DEVICE_NAME = os.environ.get("VOICE_OUTPUT_DEVICE", "CABLE Input")
_AUDIO_LOCK = threading.Lock()
_LAST_RESOLVED_DEVICE_ID = None


def resolve_output_device_id(name_substr: str = VOICE_OUTPUT_DEVICE_NAME):
    """最新のデバイス一覧から、指定名に一致する出力デバイスIDを再取得する。"""
    global _LAST_RESOLVED_DEVICE_ID
    try:
        devices = sd.query_devices()
        hostapis = sd.query_hostapis()
    except Exception as e:
        print(f"⚠️ [Audio] デバイス一覧の取得に失敗しました: {e}")
        return None

    wasapi_ids = {
        i for i, h in enumerate(hostapis)
        if "WASAPI" in str(h.get("name", "")).upper()
    }

    needle = (name_substr or "").strip().lower()
    candidates = []
    for idx, dev in enumerate(devices):
        if dev.get("max_output_channels", 0) <= 0:
            continue
        dev_name = str(dev.get("name", ""))
        if needle and needle in dev_name.lower():
            priority = 0 if dev.get("hostapi") in wasapi_ids else 1
            candidates.append((priority, idx, dev_name))

    if not candidates:
        return None

    candidates.sort(key=lambda x: (x[0], x[1]))
    _, chosen_id, chosen_name = candidates[0]

    if _LAST_RESOLVED_DEVICE_ID is not None and _LAST_RESOLVED_DEVICE_ID != chosen_id:
        print(f"🔁 [Audio] 出力デバイスIDの変化を検知: {_LAST_RESOLVED_DEVICE_ID} -> {chosen_id} ({chosen_name})")

    _LAST_RESOLVED_DEVICE_ID = chosen_id
    return chosen_id


def get_virtual_cable_device_id():
    """互換性維持用：現在の 'CABLE Input'（または環境変数指定名）のデバイスIDを返す。"""
    return resolve_output_device_id(VOICE_OUTPUT_DEVICE_NAME)


def _get_device_default_samplerate(dev_id: int, fallback: int = 48000) -> int:
    """対象デバイスの default_samplerate を安全に取得する。"""
    try:
        info = sd.query_devices(dev_id)
        sr = info.get("default_samplerate")
        if sr and float(sr) > 0:
            return int(round(float(sr)))
    except Exception:
        pass
    return int(fallback)


def _resample_linear(samples: np.ndarray, src_sr: int, dst_sr: int) -> np.ndarray:
    """外部ライブラリなしで線形補間リサンプリングを行う（未確認・音質劣化の可能性あり）。"""
    arr = np.asarray(samples, dtype=np.float32)
    if src_sr == dst_sr or arr.size == 0 or src_sr <= 0 or dst_sr <= 0:
        return arr

    duration = arr.shape[0] / float(src_sr)
    dst_len = max(1, int(round(duration * dst_sr)))
    src_x = np.linspace(0.0, 1.0, num=arr.shape[0], endpoint=False)
    dst_x = np.linspace(0.0, 1.0, num=dst_len, endpoint=False)

    if arr.ndim == 1:
        return np.interp(dst_x, src_x, arr).astype(np.float32)

    out = np.empty((dst_len, arr.shape[1]), dtype=np.float32)
    for ch in range(arr.shape[1]):
        out[:, ch] = np.interp(dst_x, src_x, arr[:, ch])
    return out


def _is_sample_rate_error(err: Exception) -> bool:
    msg = str(err).lower()
    return ("-9997" in msg) or ("invalid sample rate" in msg)


VOICE_OUTPUT_TARGET_RATE = int(os.environ.get("VOICE_OUTPUT_RATE", "0"))  # 0ならデバイス既定レートを使用


def _resolve_target_samplerate(dev_id: int | None, fallback: int = 48000) -> int:
    """再生先に合わせるサンプルレートを決める。"""
    if VOICE_OUTPUT_TARGET_RATE > 0:
        return VOICE_OUTPUT_TARGET_RATE
    if dev_id is not None:
        return _get_device_default_samplerate(dev_id, fallback=fallback)
    try:
        default_info = sd.query_devices(kind="output")
        sr = default_info.get("default_samplerate")
        if sr and float(sr) > 0:
            return int(round(float(sr)))
    except Exception:
        pass
    return int(fallback)


def _play_with_reconnect(data_np, samplerate: int, max_retries: int = 2) -> bool:
    """ロック・名前再解決・事前リサンプリング・リトライ付きで再生する。"""
    with _AUDIO_LOCK:
        last_err = None
        base_data = np.asarray(data_np, dtype=np.float32)
        base_sr = int(samplerate)
        converted_rates = set()

        for attempt in range(1, max_retries + 1):
            dev_id = resolve_output_device_id(VOICE_OUTPUT_DEVICE_NAME)
            target_sr = _resolve_target_samplerate(dev_id, fallback=48000)

            cur_data = base_data
            cur_sr = base_sr
            if base_sr != target_sr:
                cur_data = _resample_linear(base_data, base_sr, target_sr)
                cur_sr = target_sr
                if target_sr not in converted_rates:
                    print(f"🎚️ [Audio] 再生前にレートを統一: {base_sr}Hz -> {target_sr}Hz")
                    converted_rates.add(target_sr)

            if dev_id is None:
                print(
                    f"⚠️ [Audio] '{VOICE_OUTPUT_DEVICE_NAME}' が見つかりません "
                    f"(試行 {attempt}/{max_retries})。デフォルト出力へフォールバックします。"
                )
                try:
                    sd.stop()
                    sd.play(cur_data, cur_sr, blocking=True)
                    return True
                except Exception as e:
                    last_err = e
                    time.sleep(0.25)
                    continue

            try:
                sd.play(cur_data, cur_sr, device=dev_id, blocking=True)
                return True
            except Exception as e:
                last_err = e
                print(f"⚠️ [Audio] 再生エラー（dev={dev_id}, sr={cur_sr}, 試行 {attempt}/{max_retries}）: {e}")
                try:
                    sd.stop()
                except Exception:
                    pass
                time.sleep(0.25)

        print(f"❌ [Audio] 再接続に失敗したため今回の発話はスキップします: {last_err}")
        return False


def audio_player_worker():
    count = 0
    initial_id = resolve_output_device_id(VOICE_OUTPUT_DEVICE_NAME)
    if initial_id is not None:
        print(f"🎤 [音声出力・動的解決] '{VOICE_OUTPUT_DEVICE_NAME}' (初期ID: {initial_id}) にルーティングします！")
    else:
        print(f"⚠️ [警告] '{VOICE_OUTPUT_DEVICE_NAME}' が見つかりませんでした。再生時に再検索します。")

    while True:
        item = audio_queue.get()
        if item is None:
            emit_avatar_beat("tsumugi", stop=True)
            audio_queue.task_done()
            break

        adata, dtext = item
        fn = f"temp_stream_{count % 4}.wav"
        count += 1
        try:
            if dtext and subtitle_gui:
                subtitle_gui.update_tsumugi_text(dtext)

            if subtitle_gui and hasattr(subtitle_gui, "get_pois_remaining_sec"):
                wait_sec = subtitle_gui.get_pois_remaining_sec(cap_sec=2.5)
                if wait_sec > 0.05:
                    time.sleep(wait_sec)

            if adata:
                with open(fn, "wb") as f:
                    f.write(adata)
                data_np, samplerate = sf.read(fn, dtype="float32")

                duration_ms = int((len(data_np) / samplerate) * 1000) if samplerate and samplerate > 0 else 2500
                has_next = not audio_queue.empty()
                beat_duration_ms = duration_ms + (1500 if has_next else 300)
                emit_avatar_beat("tsumugi", duration_ms=beat_duration_ms, min_interval=0.0)

                _play_with_reconnect(data_np, samplerate, max_retries=2)
            elif dtext:
                emit_avatar_beat("tsumugi", duration_ms=2200, min_interval=0.0)
        except Exception as e:
            print(f"❌ [音声再生エラー]: {e}")
            emit_avatar_beat("tsumugi", stop=True)
        finally:
            if os.path.exists(fn):
                try:
                    os.remove(fn)
                except Exception:
                    pass
            audio_queue.task_done()
            if audio_queue.empty():
                emit_avatar_beat("tsumugi", stop=True)

def generate_voice_and_enqueue(raw_sentence, is_short_pause=False):
    cs = clean_text_for_voicevox(raw_sentence)
    if not cs: audio_queue.put((b"", raw_sentence)); return
    try:
        r1 = requests.post(f"{VOICEVOX_URL}/audio_query", params={"text": cs, "speaker": SPEAKER_ID}, timeout=5)
        r1.raise_for_status()
        qd = r1.json()
        qd["speedScale"] = 1.2
        if is_short_pause: qd["postPhonemeLength"] = 0.15
        r2 = requests.post(f"{VOICEVOX_URL}/synthesis", params={"speaker": SPEAKER_ID}, headers={"Content-Type": "application/json"}, data=json.dumps(qd), timeout=10)
        r2.raise_for_status()
        audio_queue.put((r2.content, raw_sentence))
    except Exception as e: print(f"\n【合成エラー】: {e}")

def process_and_enqueue_ai_text(ai_text):
    wrapped_full = smart_wrap(ai_text, max_len=32)
    all_lines = [line.strip() for line in wrapped_full.split('\n') if line.strip()]
    pages = []
    for i in range(0, len(all_lines), 2):
        chunk = all_lines[i:i+2]
        pages.append("\n".join(chunk))
    for page_text in pages:
        generate_voice_and_enqueue(page_text, is_short_pause=bool(re.search(EMOJI_PATTERN, page_text)))

def trigger_note_generation(game_title, current_game_data, recent_chats_str, is_test_mode=False):
    print(f"\n🤖 [自動化] 『{game_title}』のnote下書き生成を開始します...")
    loaded_images = []
    image_paths = []
    if os.path.exists(IMAGES_SUBDIR):
        found_files = sorted(glob.glob(os.path.join(IMAGES_SUBDIR, "*.png")) + glob.glob(os.path.join(IMAGES_SUBDIR, "*.jpg")))
        found_files = found_files[-5:]
        for path in found_files:
            try:
                img = Image.open(path)
                img.thumbnail((1024, 1024))
                loaded_images.append(img)
                image_paths.append(path)
            except Exception: pass

    prompt = f"""
あなたは毎日22時から1時間枠でハードなゲーム実況配信を行っているVTuber「音ポイス」の公式記録ライター、およびAIアシスタントの春日部つむぎです。
今回の配信ゲームタイトル: 「{game_title}」

【配信中のハイライト会話ログ・トピック】
{recent_chats_str}

上記の内容と現在のゲーム進行状況をベースに、落ち着いた大人のゲーマーらしい語り口でnote用の振り返り記事としてまとめてください。最後に「【つむぎのひとこと】」を必ず含めてください。
"""
    contents_list = [prompt] + loaded_images
    try:
        # noteまとめは現行のデフォルト品質（thinking_level未指定）を維持
        response = client.models.generate_content(model='gemini-3.8-flash', contents=contents_list)
        add_token_usage(response)
        article_body = response.text.strip()
        eyecatch_src = image_paths[0] if image_paths else "highlight_shot.png"
        final_markdown = f"![アイキャッチ画像]({eyecatch_src})\n\n---\n\n{article_body}\n\n#音ポイス #ゲーム配信"
        
        if is_test_mode:
            print("\n🧪 【テストモード】生成されたnote記事:\n", final_markdown)
            return True

        os.makedirs(DRAFTS_SUBDIR, exist_ok=True)
        filename = f"note_draft_{get_game_stream_date('%Y%m%d_%H%M')}.md"
        with open(os.path.join(DRAFTS_SUBDIR, filename), "w", encoding="utf-8") as f:
            f.write(final_markdown)
        return True
    except Exception as e:
        print(f"❌ [自動化エラー]: {e}")
        return False

# ==========================================
# 💬 わんコメのログファイルを監視するスレッド（会話中ガード機能付き）
# ==========================================
COMMENT_COOLDOWN_SEC = float(os.environ.get("COMMENT_COOLDOWN_SEC", "25.0"))
_last_comment_reply_ts = 0.0
_COMMENT_SKIP_EXACT = {"888", "8888", "草", "ｗ", "ww", "www", "了解", "り", "乙", "おつ", "ok", "OK"}


def _should_respond_to_comment(text: str, now_ts: float) -> bool:
    """コメントを拾うかどうかを判定する。"""
    t = (text or "").strip()
    if not t or len(t) <= 1:
        return False
    if t.lower() in {s.lower() for s in _COMMENT_SKIP_EXACT}:
        return False

    # つむぎ呼びかけ・質問はクールダウンを無視して優先的に拾う
    is_direct = any(w in t for w in WAKE_WORDS) or any(k in t for k in ("？", "?", "教えて", "どう思う"))
    if is_direct:
        return True

    return (now_ts - _last_comment_reply_ts) >= COMMENT_COOLDOWN_SEC


def tail_log_and_greet():
    """わんコメのコメントログを監視し、混雑時や会話中は無理に抱え込まず間引いて反応する。"""
    global _last_comment_reply_ts, chat, audio_queue

    comments_dir = r"C:\Users\goodr\AppData\Roaming\onecomme\comments"
    print(f"👀 [コメント監視] わんコメのログディレクトリを監視中: {comments_dir}")

    target_file = None
    while True:
        try:
            if os.path.exists(comments_dir):
                log_files = [
                    os.path.join(comments_dir, f)
                    for f in os.listdir(comments_dir)
                    if f.endswith(".log")
                ]
                if log_files:
                    target_file = max(log_files, key=os.path.getmtime)
                    break
            time.sleep(2.0)
        except Exception:
            time.sleep(2.0)

    print(f"📁 [コメント監視] 最新のログファイルを発見: {target_file}")

    try:
        with open(target_file, "r", encoding="utf-8") as f:
            f.seek(0, os.SEEK_END)
            while True:
                line = f.readline()
                if not line:
                    current_log_files = [
                        os.path.join(comments_dir, fn)
                        for fn in os.listdir(comments_dir)
                        if fn.endswith(".log")
                    ]
                    if current_log_files:
                        latest_file = max(current_log_files, key=os.path.getmtime)
                        if latest_file != target_file:
                            target_file = latest_file
                            f.close()
                            f = open(target_file, "r", encoding="utf-8")
                            f.seek(0, os.SEEK_END)
                            continue
                    time.sleep(0.5)
                    continue

                line = line.strip()
                if not line:
                    continue

                try:
                    log_data = json.loads(line)
                    inner_data = log_data.get("data", {})
                    if isinstance(inner_data, dict) and inner_data:
                        author = inner_data.get("name", log_data.get("name", "名無しさん"))
                        text = inner_data.get("comment", inner_data.get("speechText", ""))
                    else:
                        author = log_data.get("name", "名無しさん")
                        text = log_data.get("comment", log_data.get("text", ""))

                    if not text:
                        continue

                    # 会話中・スクショ中は待機して溜め込まず、テンポ優先でスキップ
                    if is_in_active_conversation or is_mitemite_responding:
                        continue

                    now_ts = time.time()
                    if not _should_respond_to_comment(text, now_ts):
                        continue

                    # 他スレッドの応答中なら待たずにスキップ
                    if not response_lock.acquire(blocking=False):
                        continue

                    try:
                        if is_in_active_conversation or is_mitemite_responding:
                            continue

                        print(f"\n💬 [YouTube新着コメント反応] {author}: {text}")
                        prompt = (
                            f"[配信コメント受信 - 投稿者: {author}]: {text}\n"
                            "（※リスナーのコメントに対して、システム指示のルールに沿って短くフランクに返してください。"
                            "無理に返さなくてよい相槌や流れのコメントなら 'ACK' とだけ返してください）"
                        )

                        resp = chat.send_message(prompt)
                        add_token_usage(resp)
                        txt = (getattr(resp, "text", "") or "").strip()
                        append_to_daily_full_log(
                            f"[コメント - {author}]: {text}",
                            txt if txt != "ACK" else "",
                            is_test_mode=IS_TEST_MODE,
                        )
                        save_history_and_trim(chat)

                        if txt and txt != "ACK":
                            _last_comment_reply_ts = time.time()
                            print(f"\nつむぎ（コメント対応）:\n{txt}\n")
                            t = threading.Thread(target=audio_player_worker, daemon=True)
                            t.start()
                            process_and_enqueue_ai_text(txt)
                            audio_queue.join()
                            audio_queue.put(None)
                    finally:
                        response_lock.release()

                except json.JSONDecodeError:
                    continue
                except Exception as e:
                    print(f"⚠️ [コメント処理エラー]: {e}")
                    time.sleep(1.0)
    except Exception as e:
        print(f"❌ [コメント監視スレッド例外終了]: {e}")

def listen_and_detect():
    global conversation_timer, is_in_active_conversation
    cs, rec, is_spk, st, cap_act = int(SAMPLE_RATE * 0.1), [], False, None, False
    with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype='float32') as stream:
        while True:
            data, _ = stream.read(cs)
            if np.max(np.abs(data)) > SILENCE_THRESHOLD:
                if not is_spk:
                    is_spk, cap_act = True, is_in_active_conversation
                    if idle_timer: idle_timer.cancel()
                    if conversation_timer: conversation_timer.cancel(); conversation_timer = None
                rec.append(data); st = None
            elif is_spk:
                rec.append(data)
                if st is None: st = time.time()
                elif time.time() - st > SILENCE_DURATION: break
    if not rec: return "", False
    adata = np.concatenate(rec, axis=0).flatten()
    res = audio_model.transcribe(adata, language="ja", fp16=False, no_speech_threshold=0.6)
    txt = res["text"].strip()
    if any(ng in txt for ng in NG_HALUCINATIONS): return "", False
    return txt, cap_act

def trigger_idle_speech():
    global idle_timer, is_in_active_conversation, conversation_timer
    if is_mitemite_responding or is_in_active_conversation:
        reset_idle_timer()
        return

    with response_lock:
        if is_mitemite_responding or is_in_active_conversation:
            reset_idle_timer()
            return
        print("\n 💡 (1分無言のため自発発話)")
        now = datetime.now().strftime("[%Y/%m/%d %H:%M:%S]")
        monologue_ctx = flush_monologue_buffer()
        prompt = f"{monologue_ctx}{now} [システム通知: 1分無言。実況を盛り上げる一言や音ポイスの設定を活かして1文で話しかけて]"
        try:
            resp = chat.send_message(prompt)
            add_token_usage(resp)
            txt = (getattr(resp, "text", "") or "").strip()
            append_to_daily_full_log("", txt if txt != "ACK" else "", is_test_mode=IS_TEST_MODE)
            save_history_and_trim(chat)
            if txt and txt != "ACK":
                print(f"\nつむぎ（自発）:\n{txt}\n")
                t = threading.Thread(target=audio_player_worker, daemon=True)
                t.start()
                process_and_enqueue_ai_text(txt)
                audio_queue.join(); audio_queue.put(None)
                is_in_active_conversation = True
                if conversation_timer: conversation_timer.cancel()
                conversation_timer = threading.Timer(CONVERSATION_TIMEOUT, reset_conversation_state)
                conversation_timer.start()
        except Exception as e:
            print(f"\n【自発エラー】: {e}")
        finally:
            reset_idle_timer()

def reset_idle_timer():
    global idle_timer
    if idle_timer: idle_timer.cancel()
    if is_mitemite_responding:
        return
    idle_timer = threading.Timer(IDLE_TIMEOUT, trigger_idle_speech)
    idle_timer.daemon = True
    idle_timer.start()

# ==========================================
# 📸 ショートカットキー（Ctrl + Shift + S）監視関数
# ==========================================
def screenshot_shortcut_listener():
    """Ctrl + Shift + S が押されたら、スクショ＆ツッコミ処理を強制トリガーする"""
    print("⌨️ [ホットキー監視] Ctrl + Shift + S によるスクショショートカットが有効になりました！")
    while True:
        try:
            keyboard.wait('ctrl+shift+s')
            if is_mitemite_responding:
                continue
            print("\n 📸 [ホットキー検知] Ctrl + Shift + S が押されました！プロジェクターをキャプチャします...")
            handle_mitemite_trigger(manual_utxt="見て見て（ホットキー操作）")
            time.sleep(1.0)
        except Exception as e:
            print(f"⚠️ [ホットキー監視エラー]: {e}")
            time.sleep(1.0)

def handle_mitemite_trigger(manual_utxt="みてみて"):
    """画像はチャット履歴に残さず単発生成し、つむぎのリアクションテキストだけを履歴へ追加する"""
    global is_in_active_conversation, is_mitemite_responding, conversation_timer, idle_timer, chat, audio_queue

    if is_mitemite_responding:
        print("⚠️ [スクショ] すでにスクショ応答中のためスキップします。")
        return

    with response_lock:
        is_mitemite_responding = True
        is_in_active_conversation = True
        if idle_timer:
            idle_timer.cancel()
        if conversation_timer:
            conversation_timer.cancel()

        now = datetime.now().strftime("[%Y/%m/%d %H:%M:%S]")
        print("🔎 [スクショ 1/4] ウィンドウをキャプチャ中...")
        raw_img, img_bytes = capture_projector_window()
        monologue_ctx = flush_monologue_buffer()
        user_log_label = f"{now} [ポイスせんパイからの要望]: {manual_utxt}"
        prompt_text = f"{monologue_ctx}{user_log_label}"

        try:
            recent_context = extract_text_only_history(chat, limit=6)

            if raw_img:
                os.makedirs(IMAGES_SUBDIR, exist_ok=True)
                timestamp_str = datetime.now().strftime('%Y%m%d_%H%M%S')
                highlight_filepath = os.path.join(IMAGES_SUBDIR, f"highlight_{timestamp_str}.png")
                try:
                    raw_img.save(highlight_filepath, "PNG")
                    print(f"💾 [スクショ 2/4] 元画像を保存しました: {highlight_filepath}")
                except Exception as e:
                    print(f"⚠️ [スクショ保存エラー]: {e}")
            else:
                print("⚠️ [スクショ 2/4] 元画像が取得できませんでした。")

            if IS_TEST_MODE:
                print("🧪 [スクショ 3/4] テストモードのため画像なしでGeminiへ送信中...")
                one_shot_contents = recent_context + [
                    types.Content(
                        role="user",
                        parts=[
                            types.Part.from_text(
                                text=f"{prompt_text}\n（※現在はテストモードのため画像は送信されていません。スクショを撮ったことに対して短く反応してください）"
                            )
                        ]
                    )
                ]
            elif img_bytes:
                print("🚀 [スクショ 3/4] 軽量画像をGeminiへ送信中...")
                image_part = types.Part.from_bytes(data=img_bytes, mime_type="image/jpeg")
                one_shot_contents = recent_context + [
                    types.Content(
                        role="user",
                        parts=[
                            types.Part.from_text(text=f"{prompt_text}\n（※ゲーム画面のスクショを確認し、短い感想やツッコミを返してください）"),
                            image_part
                        ]
                    )
                ]
            else:
                print("🚀 [スクショ 3/4] キャプチャ失敗のためテキストのみでGeminiへ送信中...")
                one_shot_contents = recent_context + [
                    types.Content(
                        role="user",
                        parts=[types.Part.from_text(text=f"{prompt_text} (画面キャプチャ失敗)")]
                    )
                ]

            resp = client.models.generate_content(
                model="gemini-3.8-flash",
                config=LIVE_CHAT_CONFIG,
                contents=one_shot_contents
            )
            add_token_usage(resp)
            txt = (getattr(resp, "text", "") or "").strip()
            print(f"✅ [スクショ 4/4] Gemini応答を受信しました: {txt}")

            updated_text_hist = extract_text_only_history(chat, limit=MAX_LIVE_HISTORY - 2)
            updated_text_hist.append(types.Content(role="user", parts=[types.Part.from_text(text=f"{prompt_text}（スクショ共有）")]))
            if txt:
                updated_text_hist.append(types.Content(role="model", parts=[types.Part.from_text(text=txt)]))

            chat = client.chats.create(
                model="gemini-3.8-flash",
                config=LIVE_CHAT_CONFIG,
                history=updated_text_hist
            )

            append_to_daily_full_log(f"{user_log_label}（スクショ共有）", txt, is_test_mode=IS_TEST_MODE)
            save_history_and_trim(chat)

            if txt and txt != "ACK":
                print(f"\nつむぎ（スクショ反応）:\n{txt}\n")
                t = threading.Thread(target=audio_player_worker, daemon=True)
                t.start()
                process_and_enqueue_ai_text(txt)
                audio_queue.put(None)
                t.join(timeout=20.0)
                time.sleep(1.0)
        except Exception as e:
            print(f"❌ [スクショAI送信エラー]: {e}")
            traceback.print_exc()
        finally:
            is_mitemite_responding = False
            is_in_active_conversation = False
            reset_idle_timer()

def trigger_opening_greeting():
    """配信・システム起動時に、つむぎちゃんから開幕の挨拶を先制発話する"""
    global idle_timer, is_in_active_conversation, conversation_timer, chat, audio_queue

    with response_lock:
        if idle_timer:
            idle_timer.cancel()
        if conversation_timer:
            conversation_timer.cancel()

        now = datetime.now().strftime("[%Y/%m/%d %H:%M:%S]")
        monologue_ctx = flush_monologue_buffer()
        prompt = (
            f"{monologue_ctx}{now} [システム通知: 配信・セッション開始直後。"
            "「ポイーッス！」をベースにつむぎらしく少しアレンジした開幕の挨拶と、"
            "ポイスせんパイへ軽く話しかける一言を1〜2文で元気に返してください]"
        )

        try:
            resp = chat.send_message(prompt)
            add_token_usage(resp)
            txt = (getattr(resp, "text", "") or "").strip()
            append_to_daily_full_log("", txt if txt != "ACK" else "", is_test_mode=IS_TEST_MODE)
            save_history_and_trim(chat)

            if txt and txt != "ACK":
                print(f"\nつむぎ（開幕挨拶）:\n{txt}\n")
                t = threading.Thread(target=audio_player_worker, daemon=True)
                t.start()
                process_and_enqueue_ai_text(txt)
                audio_queue.join()
                audio_queue.put(None)

                # 開幕直後はそのまま会話しやすい状態にしてタイマーをセット
                is_in_active_conversation = True
                conversation_timer = threading.Timer(CONVERSATION_TIMEOUT, reset_conversation_state)
                conversation_timer.start()
            else:
                is_in_active_conversation = False
        except Exception as e:
            print(f"\n【開幕挨拶エラー】: {e}")
            is_in_active_conversation = False
        finally:
            reset_idle_timer()

def build_balanced_chats_str(history_list, max_entries=120):
    """配信ログ全体から前半・中盤・終盤（直近）をバランスよく抽出し、時系列順の文字列にする"""
    if not history_list:
        return ""

    formatted = [f"[{e.get('role', 'user')}]: {e.get('text', '')}" for e in history_list if e.get("text", "")]
    total = len(formatted)
    if total <= max_entries:
        return "\n".join(formatted)

    # 直近（終盤）を多めに残しつつ、前半・中盤からも均等にサンプリング
    tail_count = max_entries // 2
    head_mid_budget = max_entries - tail_count
    head_count = head_mid_budget // 2
    mid_count = head_mid_budget - head_count

    head_slice = formatted[:head_count]
    mid_start = max(head_count, (total - tail_count) // 2 - mid_count // 2)
    mid_slice = formatted[mid_start:mid_start + mid_count]
    tail_slice = formatted[-tail_count:]

    # インデックス順にマージして重複を除去（時系列を維持）
    picked = {}
    for idx, line in enumerate(head_slice):
        picked[idx] = line
    for offset, line in enumerate(mid_slice):
        picked[mid_start + offset] = line
    tail_start = total - tail_count
    for offset, line in enumerate(tail_slice):
        picked[tail_start + offset] = line

    ordered_lines = []
    prev_idx = -1
    for idx in sorted(picked.keys()):
        if prev_idx != -1 and idx - prev_idx > 1:
            ordered_lines.append("...（中略）...")
        ordered_lines.append(picked[idx])
        prev_idx = idx

    return "\n".join(ordered_lines)

def main_conversation_loop():
    global is_in_active_conversation, conversation_timer, current_game_safe, current_game_data, IS_TEST_MODE
    print(f"\n=== 春日部つむぎ（モード: {'テストモード' if IS_TEST_MODE else current_game_data.get('game_title', 'フリーモード')}）起動完了！ ===")

    # GUIや音声出力の準備が整うのを少し待ってから開幕挨拶
    time.sleep(1.5)
    trigger_opening_greeting()

    while True:
        try:
            utxt, rec_act = listen_and_detect()
            if not utxt:
                reset_idle_timer()
                continue
            
            if is_mitemite_responding:
                continue

            if subtitle_gui: subtitle_gui.update_pois_text(utxt)
            
            now = datetime.now().strftime("[%Y/%m/%d %H:%M:%S]")
            should_resp = any(w in utxt for w in WAKE_WORDS) or rec_act
            
            is_note_trigger = ("note" in utxt.lower() or "ノート" in utxt) and ("まとめ" in utxt or "書い" in utxt)
            if should_resp and is_note_trigger:
                with response_lock:
                    flush_monologue_buffer()
                    print("\n 📝 「noteにまとめて」検知！ゲームメモリの更新とハイライト下書き生成を開始します...")
                    ack_speech = "了解ですパイセン！まとめと記憶のアップデート、やっちゃいますね！"
                    print(f"\nつむぎ:\n{ack_speech}\n")
                    t = threading.Thread(target=audio_player_worker, daemon=True)
                    t.start()
                    process_and_enqueue_ai_text(ack_speech)
                    audio_queue.join(); audio_queue.put(None)
                    
                    # 当日の全件ログ（なければchat_history.json）からダイジェストを抽出
                    history_list = []
                    daily_log_path = get_daily_full_log_path()
                    source_log_file = daily_log_path if os.path.exists(daily_log_path) else HISTORY_FILE
                    if os.path.exists(source_log_file):
                        with open(source_log_file, "r", encoding="utf-8") as f:
                            try: history_list = json.load(f)
                            except: pass
                    
                    recent_chats_str = build_balanced_chats_str(history_list, max_entries=120)
                    
                    current_game_safe, current_game_data = update_game_memory_on_note(
                        current_game_safe, recent_chats_str, current_game_data, is_test_mode=IS_TEST_MODE
                    )
                    game_title = current_game_data.get("game_title", "ゲーム実況") if current_game_data else "ゲーム実況"
                    success = trigger_note_generation(game_title, current_game_data, recent_chats_str, is_test_mode=IS_TEST_MODE)
                    fin_speech = "お待たせしました！ノートの下書き保存完了です！" if success else "エラーが起きちゃいました…"
                    
                    print(f"\nつむぎ:\n{fin_speech}\n")
                    t2 = threading.Thread(target=audio_player_worker, daemon=True)
                    t2.start()
                    process_and_enqueue_ai_text(fin_speech)
                    audio_queue.join(); audio_queue.put(None)
                    reset_idle_timer()
                continue

            is_mitemite = "みてみて" in utxt or "見て見て" in utxt
            if should_resp and is_mitemite:
                handle_mitemite_trigger(manual_utxt=utxt)
                continue

            # ★ 返答不要の独り言はAPIへ送らずローカルバッファへ蓄積（全件ログには即記録）
            if not should_resp:
                add_monologue_to_buffer(now, utxt)
                append_to_daily_full_log(f"{now} [実況者の独り言]: {utxt}", "", is_test_mode=IS_TEST_MODE)
                reset_idle_timer()
                continue

            with response_lock:
                if is_mitemite_responding:
                    continue
                monologue_ctx = flush_monologue_buffer()
                prompt = f"{monologue_ctx}{now} {utxt}"

                is_in_active_conversation = True
                if conversation_timer: conversation_timer.cancel()

                resp = chat.send_message(prompt)
                add_token_usage(resp)
                txt = (getattr(resp, "text", "") or "").strip()
                append_to_daily_full_log(prompt, txt if txt != "ACK" else "", is_test_mode=IS_TEST_MODE)
                save_history_and_trim(chat)

                if txt == "ACK" or not txt:
                    is_in_active_conversation = False
                    reset_idle_timer()
                    continue
                
                print(f"\nつむぎ:\n{txt}\n")
                t = threading.Thread(target=audio_player_worker, daemon=True)
                t.start()
                process_and_enqueue_ai_text(txt)
                
                audio_queue.join()
                audio_queue.put(None)
                
                reset_idle_timer()
                
                if conversation_timer: conversation_timer.cancel()
                conversation_timer = threading.Timer(CONVERSATION_TIMEOUT, reset_conversation_state)
                conversation_timer.start()
        except Exception as e:
            is_in_active_conversation = False
            print(file=sys.stderr)
            print(f"\n【全体エラー】: {e}")
            traceback.print_exc()
            time.sleep(1)

loop_thread = threading.Thread(target=main_conversation_loop, daemon=True)
loop_thread.start()

comment_thread = threading.Thread(target=tail_log_and_greet, daemon=True)
comment_thread.start()

shortcut_thread = threading.Thread(target=screenshot_shortcut_listener, daemon=True)
shortcut_thread.start()

if __name__ == "__main__":
    try:
        start_avatar_server_if_needed()
        subtitle_gui = BubbleSubtitleWindow()
        time.sleep(0.5)
        refresh_obs_browser_sources()
        subtitle_gui.run()
        if _AVATAR_SERVER_PROC is not None:
            _AVATAR_SERVER_PROC.terminate()
    except KeyboardInterrupt:
        print("\n" + "="*45)
        print(" 👋 【つむぎシステム終了】お疲れ様でした！")
        print(f" 📊 今回の配信セッション累計トークン消費量:")
        print(f"   - 入力 (Prompt)    : {total_prompt_tokens:,} tokens")
        print(f"   - 出力 (Candidates): {total_candidates_tokens:,} tokens")
        print(f"   - 合計             : {total_prompt_tokens + total_candidates_tokens:,} tokens")
        print("="*45)
        if _AVATAR_SERVER_PROC is not None:
            try:
                _AVATAR_SERVER_PROC.terminate()
            except Exception:
                pass
        os._exit(0)