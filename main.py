import tkinter as tk
from tkinter import ttk, filedialog
import ttkbootstrap as tb
from tkinterdnd2 import TkinterDnD, DND_FILES
from tkinter import messagebox
import json
import os
import subprocess
import sys
from PIL import Image, ImageDraw, ImageTk
import math
import random
from datetime import datetime, timedelta, time
import zoneinfo
import calendar
from datetime import date
import uuid

from PIL import Image
import tempfile
from services.teaser_service import decode_mask, encode_mask, generate_teaser, render_teaser_image

from dotenv import load_dotenv
from openai import OpenAI   # ⬅ NEW

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# Global OpenAI client (uses OPENAI_API_KEY from your .env)
client = OpenAI()           # ⬅ NEW

# ---------------------------------------------------------
# Calendar JSON Persistence
# ---------------------------------------------------------
SCHEDULED_POSTS_FILE = os.path.join(BASE_DIR, "scheduled_posts.json")
POST_TO_DESTINATIONS = ["main", "vault"]
CTA_DESTINATIONS = ["dm", "fanvue", "vault", "main", "custom"]
CONTENT_VAULT_BUTTON_TEXT = "🔥 Content Vault"
MAIN_CHANNEL_BUTTON_TEXT = "📢 Main Channel"
AUTO_CTA_BUTTON_TEXTS = (CONTENT_VAULT_BUTTON_TEXT, MAIN_CHANNEL_BUTTON_TEXT)

if "--get-chat" not in sys.argv:
    print("Loading JSON from:", SCHEDULED_POSTS_FILE)

def ensure_calendar_file():
    """Create scheduled_posts.json if missing."""
    if not os.path.exists(SCHEDULED_POSTS_FILE):
        with open(SCHEDULED_POSTS_FILE, "w", encoding="utf-8") as f:
            json.dump({"posts": []}, f, indent=4)


def get_post_channel_id(post_to):
    """Resolve which Telegram channel a post should be sent to."""
    if post_to == "vault":
        return os.getenv("TELEGRAM_VAULT_CHANNEL_ID", "").strip()
    return (
        os.getenv("TELEGRAM_CHANNEL_ID", "").strip()
        or os.getenv("TELEGRAM_CHAT_ID_AVA", "").strip()
    )


def get_cta_destination_url(destination, custom_url=""):
    """Resolve CTA destination URLs from env, leaving custom URLs user-managed."""
    if destination == "dm":
        return os.getenv("DMGATE_URL_AVA", "https://t.me/avablackthorne").strip()
    if destination == "fanvue":
        return os.getenv("AVA_FANVUE_URL", "https://avablackthorne.net/").strip()
    if destination == "vault":
        return os.getenv("TELEGRAM_CONTENT_VAULT_URL", "").strip()
    if destination == "main":
        return os.getenv("TELEGRAM_MAIN_CHANNEL_URL", "").strip()
    return (custom_url or "").strip()
 
# ---------------------------------------------------------
# Load personas
# ---------------------------------------------------------
def load_personas():
    config_path = os.path.join(os.path.dirname(__file__), "bots.json")

    if not os.path.exists(config_path):
        raise FileNotFoundError("ERROR: bots.json not found")

    with open(config_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    personas = data.get("personas", {})
    if not personas:
        raise ValueError("No personas found in bots.json")

    return personas

GATEWAY_POST_COPY = "💋 Welcome to Ava’s world\n\nChoose where you want to go first 👇"


def build_gateway_keyboard():
    """Build Ava's pinned gateway keyboard with vertically stacked URL buttons."""
    chat_url = os.getenv("TELEGRAM_AVA_CHAT_URL", "https://t.me/AvaOfficialDMsBot").strip()
    vault_url = os.getenv(
        "TELEGRAM_CONTENT_VAULT_URL",
        "https://t.me/YOUR_VAULT_CHANNEL_USERNAME"
    ).strip()

    if not chat_url or not vault_url:
        raise ValueError("Gateway URLs are missing in .env.")

    for label, url in (("TELEGRAM_AVA_CHAT_URL", chat_url), ("TELEGRAM_CONTENT_VAULT_URL", vault_url)):
        if not url.startswith(("http://", "https://", "tg://")):
            raise ValueError(f"{label} must start with http://, https://, or tg://.")

    return {
        "inline_keyboard": [
            [{"text": "💬 Chat With Ava", "url": chat_url}],
            [{"text": "🔥 Content Vault", "url": vault_url}],
        ]
    }


def send_gateway_post(dry_run=False):
    """Send Ava's channel gateway post. Pin it manually in Telegram after sending."""
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN_AVA", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID_AVA", "").strip()

    keyboard = build_gateway_keyboard()

    if dry_run:
        print("Gateway post dry run. Nothing was sent to Telegram.")
        print("\nMessage text:")
        print(GATEWAY_POST_COPY)
        print("\nChannel destination:")
        print(chat_id or "<missing TELEGRAM_CHAT_ID_AVA>")
        print("\nButtons:")
        for row in keyboard["inline_keyboard"]:
            button = row[0]
            print(f"- {button['text']}")
            print(f"  URL: {button['url']}")
        return None

    import requests

    if not bot_token or not chat_id:
        raise ValueError("Missing TELEGRAM_BOT_TOKEN_AVA or TELEGRAM_CHAT_ID_AVA in .env.")

    send_message_url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    response = requests.post(
        send_message_url,
        data={
            "chat_id": chat_id,
            "text": GATEWAY_POST_COPY,
            "reply_markup": json.dumps(keyboard),
            "disable_web_page_preview": "true",
        },
        timeout=30,
    )

    if not response.ok:
        try:
            error_detail = response.json().get("description", response.text)
        except Exception:
            error_detail = response.text
        raise RuntimeError(f"Telegram rejected the gateway post: {error_detail}")

    result = response.json().get("result", {})
    message_id = result.get("message_id")

    print("Gateway post sent to Ava's channel.")
    if message_id:
        print(f"Message ID: {message_id}")
    print("Next step: open Ava's Telegram channel, long-press/right-click this gateway post, and choose Pin.")
    print("Use 'Notify all members' only if you want subscribers alerted.")

# ---------------------------------------------------------
# Telegram Batch Scheduler — with Sticky Hover Preview
# ---------------------------------------------------------
def print_telegram_chat(chat_id):
    """Print a Telegram chat's numeric ID and title using the configured Ava bot."""
    import urllib.error
    import urllib.parse
    import urllib.request

    bot_token = os.getenv("TELEGRAM_BOT_TOKEN_AVA", "").strip()
    if not bot_token:
        raise ValueError("Missing TELEGRAM_BOT_TOKEN_AVA in .env.")

    data = urllib.parse.urlencode({"chat_id": chat_id}).encode()
    try:
        with urllib.request.urlopen(
            f"https://api.telegram.org/bot{bot_token}/getChat",
            data=data,
            timeout=30,
        ) as response:
            result = json.loads(response.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as e:
        error_body = e.read().decode("utf-8", errors="replace")
        try:
            error_detail = json.loads(error_body).get("description", error_body)
        except Exception:
            error_detail = error_body
        raise RuntimeError(f"Telegram getChat failed: {error_detail}")

    chat = result.get("result", {})
    print(f"Channel ID: {chat.get('id')}")
    print(f"Channel title: {chat.get('title') or chat.get('first_name') or ''}")
    return chat


class TelegramBatchScheduler:

    # ---------------------------------------------------------
# MASTER LIST OF MICRO-OPENERS (250+)
# Persona-neutral, seductive, 3–6 words, incomplete by design
# ---------------------------------------------------------
    CAPTION_OPENERS = [
        "I've been thinking…",
        "Be honest with me…",
        "Tell me something…",
        "I shouldn’t say this but…",
        "I have a question…",
        "Let me tease you…",
        "Want to know a secret…",
        "I’ve been wondering…",
        "Come a little closer…",
        "Let me tempt you…",
        "I’m in a mood…",
        "Guess what I’m thinking…",
        "I have an idea…",
        "I shouldn't admit this but…",
        "Let me whisper something…",
        "You’re not ready for this…",
        "I hope you're ready…",
        "Tell me you’re curious…",
        "I’ve got a suspicion…",
        "Want a little distraction…",
        "I’ve been debating something…",
        "Let me test something…",
        "I wonder about you…",
        "I shouldn’t be saying this…",
        "I’ve been holding back…",
        "You're going to like this…",
        "I have a thought…",
        "Want to play a little…",
        "Let me spark something…",
        "I’ve been imagining…",
        "Wanna indulge a bit…",
        "I might regret saying this but…",
        "Let me confess something…",
        "Been craving a reaction…",
        "I’ve been plotting something…",
        "I’m tempted to ask…",
        "I’ve been feeling bold…",
        "I can’t help thinking…",
        "Let me stir things up…",
        "I shouldn’t tease but…",
        "Can I tempt you…",
        "I’m curious about something…",
        "Let me try something…",
        "I’ve been missing something…",
        "Want to get distracted…",
        "Let me check something…",
        "Guess what I noticed…",
        "I want your attention…",
        "I’ve been replaying a thought…",
        "Should I say this…",
        "Let me admit something…",
        "You might enjoy this…",
        "I’ve got a little dare…",
        "Want to hear a thought…",
        "I’ve been feeling playful…",
        "Let me poke your curiosity…",
        "I’m thinking something risky…",
        "Want a tiny confession…",
        "I feel like teasing…",
        "Let me push your focus…",
        "I’m wondering what you’d say…",
        "You’re making me curious…",
        "Should I tempt you…",
        "I can’t stop thinking…",
        "Want me to be honest…",
        "Let me check your reaction…",
        "I’ve got a question for you…",
        "You might like this thought…",
        "I’m debating saying this…",
        "Want to play with an idea…",
        "I’ve been feeling wicked…",
        "Let me tease your imagination…",
        "Something crossed my mind…",
        "I’ve been in a mood…",
        "Want to feel tempted…",
        "Let me see something…",
        "I’m curious how you'd react…",
        "You're on my mind…",
        "Let me try a thought…",
        "I’ve been itching to ask…",
        "Want to flirt a little…",
        "Let me nudge your thoughts…",
        "I’m feeling daring…",
        "I’ve been saving a thought…",
        "Want a tiny tease…",
        "Let me offer a temptation…",
        "I’ve been daydreaming…",
        "You're making me bold…",
        "Let me stir your curiosity…",
        "Something tells me you'd like…",
        "I’ve been meaning to ask…",
        "Want a wicked thought…",
        "Let me whisper an idea…",
        "I’m tempted by a thought…",
        "Something’s been tugging at me…",
        "Want a small confession…",
        "Let me share a thought…",
        "I’m wondering about your reaction…",
        "Want me to tease you…",
        "I have a playful thought…",
        "Let me float an idea…",
        "I’ve been replaying a moment…",
        "Want me to distract you…",
        "I’ve been curious lately…",
        "Let me tempt your imagination…",
        "I’m testing a theory…",
        "Want a little fantasy…",
        "Let me guess something…",
        "I’m playing with a thought…",
        "You've been on my mind more…",
        "Let me suggest something…",
        "I’m weighing a risky idea…",
        "Want to taste a tease…",
        "Something’s been lingering with me…",
        "I’ve been mulling something over…",
        "Want me to be daring…",
        "Let me nudge your desire…",
        "I’m thinking about your reaction…",
        "Want a mental detour…",
        "Let me start a spark…",
        "I’ve been entertaining something…",
        "Want a tempting thought…",
        "Let me open with this…",
        "Something caught my attention…",
        "I’m feeling mischievous…",
        "Want a little fantasy break…",
        "Let me push a boundary…",
        "I’ve been craving attention…",
        "Want me to risk a thought…",
        "Let me tease a possibility…",
        "I’ve got an itch to say…",
        "Want something irresistible…",
        "Let me drop a hint…",
        "I’m toying with an idea…",
        "Want a gentle temptation…",
        "Let me test your curiosity…",
        "Something’s been circling my brain…",
        "Want to flirt with a thought…",
        "Let me see what happens…",
        "I’ve been building a thought…",
        "Want a slow tease…",
        "Let me explore something…",
        "I’m tempted to admit…",
        "Something is calling for attention…",
        "Want an irresistible nudge…",
        "Let me tempt you gently…",
        "I’m caught on a thought…",
        "Want to hear something daring…",
        "Let me try a tease…",
        "I’ve been watching and thinking…",
        "Something tells me you’d react…",
        "Want a dangerous thought…",
        "Let me provoke your curiosity…",
        "I’ve been circling an idea…",
        "Want a secret hint…",
        "Let me warm you up…",
        "I’m leaning toward a tease…",
        "Something’s been tickling my mind…",
        "Want me to push the line…",
        "Let me whisper temptation…",
        "I’m considering being bold…",
        "Something has me tempted…",
        "Want to entertain a thought…",
        "Let me paint a tease…",
        "I’m feeling magnetic…",
        "Something sparked an idea…",
        "Want me to stir you…",
        "Let me toy with this…",
        "I’m close to admitting something…",
        "Something's telling me to tease…",
        "Want a thought you can’t ignore…",
        "Let me tempt you further…",
        "I’m getting that teasing urge…",
        "Something’s pulling my attention…",
        "Want the thought I’m holding…",
        "Let me push your imagination…",
        "I’m dancing with a thought…",
        "Something about this moment…",
        "Want me to go on…",
        "Let me open a tempting thought…",
        "I’m brewing a confession…",
        "Something’s daring me to speak…",
        "Want me to make things interesting…",
        "Let me see your reaction…",
        "I’m balancing a tease…",
        "Something’s nudging me…",
        "Want me to take the lead…",
        "Let me start gently…",
        "I’m inspired by a thought…",
        "Something’s rising in my mind…",
        "Want to hear a tease…",
        "Let me tempt your attention…",
        "I’m lingering on an idea…",
        "Something wants to be teased…",
        "Want me to drop the thought…",
        "Let me try this angle…",
        "I’m feeling delightfully wicked…",
        "Something’s urging me to tease…",
        "Want the whisper in my mind…",
        "Let me give you a spark…",
        "I’m thinking something delicious…",
        "Something tugged at my thoughts…",
        "Want a thought meant just for you…",
        "Let me sharpen this tease…",
        "I’m succumbing to curiosity…",
        "Something wants your attention…",
        "Want me to go further…",
        "Let me build the tension…",
        "I’m hovering over a thought…",
        "Something has me intrigued…",
        "Want what I’m thinking…",
        "Let me share the impulse…",
        "I’m leaning into the mood…",
        "Something is whispering to me…",
        "Want a taste of my thoughts…",
        "Let me follow this urge…",
        "I’m drifting into temptation…",
        "Something wants to escape…",
        "Want me to push it…",
        "Let me say this softly…",
        "I’m teasing myself thinking…",
        "Something’s been swirling for hours…",
        "Want me to finish the thought…",
        "Let me toy with your curiosity…",
        "I’m caught between teasing and telling…",
        "Something about you does this…",
        "Want the thought I keep hiding…",
        "Let me tempt a little bolder…",
    ]


    def __init__(self, root):
        self.root = root

        self.openai_client = OpenAI(
            api_key=os.getenv("OPENAI_API_KEY")
        )
        self.root.title("Telegram Batch Scheduler")

        self.silent_calendar_refresh = False

        # Ensure calendar JSON exists
        ensure_calendar_file()

        self.root.geometry("1200x900")
        self.root.resizable(False, False)

        # Media storage
        self.media_files = []  # { path, thumb, is_video }

        # Load personas
        self.persona_data = load_personas()
        self.persona_names = list(self.persona_data.keys())

        # UI Vars
        self.selected_persona = tk.StringVar(value="ava.blackthorne")
        self.start_date = tk.StringVar()
        self.posts_per_day = tk.StringVar(value="2")

        # ---------------------------------------------------------
        # CAPTION OPENER STATE (TRACKS USED OPENERS PER SESSION)
        # ---------------------------------------------------------
        self.used_openers = set()

        # ---------------------------------------------------------
        # CTA SYSTEM VARIABLES (NEW — REQUIRED FOR POST NOW)
        # ---------------------------------------------------------
        self.cta_enabled_var = tk.BooleanVar(value=False)
        self.cta_destination_var = tk.StringVar(value="dm")
        self.post_to_var = tk.StringVar(value="main")
        self.cta_label_entry = None   # assigned when building CTA row
        self.cta_value_entry = None   # assigned when building CTA row

        # --- Official EST Time Blocks ---
        self.time_blocks_est = {
            1: [(20, 0, 23, 30)],                   # Night only
            2: [(10, 0, 12, 30), (20, 0, 23, 30)],  # Morning + Night
            3: [(10, 0, 12, 30), (14, 30, 17, 0), (20, 0, 23, 30)]
        }

        # Pagination
        self.current_page = 1
        self.total_pages = 1

        # Sticky preview window + calendar popup
        self.preview_win = None
        self.active_day_popup = None

        # ---------------------------------------------------------
        # STICKY POPUP HOVER STATE (NEW)
        # ---------------------------------------------------------
        self.hovering_day = False
        self.hovering_popup = False

        # ---------------------------------------------------------
        # BUILD MAIN UI
        # ---------------------------------------------------------
        self.build_ui()

        # ---------------------------------------------------------
        # OPTIONAL: Existing batch popup on app launch
        # ---------------------------------------------------------

        # Ensure popup system is not blocked BEFORE running the check
        self.modal_open = False
        self.should_close_popup = False
        self.suppress_popup = False    # Allow startup popup always
        self.block_calendar_popups = False

        # Trigger the scheduled-posts popup as soon as the UI is idle
        self.root.after_idle(self.check_existing_batches_on_launch)

        # Hide preview when mouse leaves entire app window
        self.root.bind("<Leave>", self.force_hide_preview)

        # Track calendar window + grid
        self.calendar_window = None
        self.calendar_grid_frame = None

    def pick_unique_opener(self):
        """
        Return a non-repeating opener from CAPTION_OPENERS.
        Resets automatically when all have been used.
        """
        # All unused openers
        available = [o for o in self.CAPTION_OPENERS if o not in self.used_openers]

        # If all openers were used → reset pool
        if not available:
            self.used_openers.clear()
            available = self.CAPTION_OPENERS[:]

        # Pick one
        opener = random.choice(available)

        # Mark it as used
        self.used_openers.add(opener)

        return opener



    # ---------------------------------------------------------
    # OPEN CALENDAR VIEW (NEW FUNCTION GOES HERE)
    # ---------------------------------------------------------
    def open_calendar_view(self):
        """Opens the master calendar window with a responsive full-screen calendar."""

        # ---------------------------------------------------------
        # CHECK IF THIS IS A SILENT REFRESH
        # ---------------------------------------------------------
        silent_refresh = getattr(self, "silent_calendar_refresh", False)

        # ---------------------------------------------------------
        # CREATE CALENDAR WINDOW (only once)
        # ---------------------------------------------------------
        if self.calendar_window is None or not self.calendar_window.winfo_exists():
            
            # First time → create calendar window
            self.calendar_window = tk.Toplevel(self.root)
            self.calendar_window.title("Scheduled Calendar")
            self.calendar_window.state("zoomed")
            self.calendar_window.configure(bg="#f5f5f5")

            # ===============================
            # CLEANUP WHEN WINDOW IS CLOSED
            # ===============================
            def _on_close():

                # Destroy Calendar Window
                if self.calendar_window:
                    try:
                        self.calendar_window.destroy()
                    except:
                        pass

                self.calendar_window = None
                self.calendar_grid_frame = None

                # ---------------------------
                # Destroy Hover Popup
                # ---------------------------
                if hasattr(self, "active_day_popup") and self.active_day_popup:
                    try:
                        self.active_day_popup.destroy()
                    except:
                        pass
                    self.active_day_popup = None

                # ---------------------------
                # Destroy Preview Window
                # ---------------------------
                if hasattr(self, "preview_win") and self.preview_win:
                    try:
                        self.preview_win.destroy()
                    except:
                        pass
                    self.preview_win = None

                # ---------------------------
                # 🔥 EXIT FULL APPLICATION
                # ---------------------------
                try:
                    self.root.destroy()
                except:
                    pass

            # Bind the close protocol
            self.calendar_window.protocol("WM_DELETE_WINDOW", _on_close)

        # Reference for shorter usage later
        cal = self.calendar_window


        # ---------------------------------------------------------
        # IMPORTANT:
        # No lift/focus here if silent refresh!!
        # ---------------------------------------------------------
        if not silent_refresh:
            try:
                cal.lift()
                cal.focus_force()
            except:
                pass

        # ======================================================
        # CLEAR ALL CHILDREN (rebuild UI cleanly)
        # ======================================================
        for widget in cal.winfo_children():
            widget.destroy()

        # ======================================================
        # LOAD POSTS
        # ======================================================
        try:
            with open(SCHEDULED_POSTS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            posts = data.get("posts", [])
        except:
            posts = []

        # -------------------------------------------------------
        # Build list of all months containing posts
        # -------------------------------------------------------
        months = set()
        for p in posts:
            try:
                ts = datetime.strptime(p["scheduled_time"], "%Y-%m-%d %H:%M:%S")
                months.add((ts.year, ts.month))
            except:
                continue

        self.month_list = sorted(list(months))

        # -------------------------------------------------------
        # Determine default month/year for calendar view
        # -------------------------------------------------------
        manual_flag = getattr(self, "manual_month_change", False)

        if not posts:
            today = date.today()
            year = today.year
            month = today.month

        elif not manual_flag:
            # FIRST LOAD — jump to earliest month with posts
            first_ts = datetime.strptime(posts[0]["scheduled_time"], "%Y-%m-%d %H:%M:%S")
            year = first_ts.year
            month = first_ts.month

        else:
            # USER NAVIGATION — keep current month
            year = getattr(self, "calendar_year", date.today().year)
            month = getattr(self, "calendar_month", date.today().month)

        # Save active month
        self.calendar_year = year
        self.calendar_month = month

        # Compute month index safely
        try:
            self.month_index = self.month_list.index((year, month))
        except ValueError:
            self.month_index = 0

        month_name = calendar.month_name[month]

        # ================================
        # MAIN LAYOUT GRID
        # ================================
        cal.grid_rowconfigure(0, weight=0)
        cal.grid_rowconfigure(0, weight=0)  # Top bar fixed height
        cal.grid_rowconfigure(1, weight=1)  # Calendar grows to fill
        cal.grid_rowconfigure(1, weight=1)
        cal.grid_columnconfigure(0, weight=1)

        # -------------------------------------------------------
        # TOP BAR
        # -------------------------------------------------------
        top_bar = tk.Frame(cal, bg="#f5f5f5")
        top_bar.grid(row=0, column=0, sticky="ew", pady=(10, 5))

        title_label = tk.Label(
            top_bar,
            text=f"📅 {month_name} {year}",
            font=("Segoe UI", 20, "bold"),
            bg="#f5f5f5",
            fg="#222222"
        )
        title_label.pack(side="left", padx=20)

        # -------------------------------------------------------
        # NAVIGATION FRAME
        # -------------------------------------------------------
        nav_frame = tk.Frame(top_bar, bg="#f5f5f5")
        nav_frame.pack(side="left", expand=True)
        self.nav_frame = nav_frame

        # NEXT BUTTON
        next_btn = tk.Label(
            nav_frame,
            text="Next Month →",
            font=("Segoe UI", 11, "bold"),
            fg="#004aad",
            bg="#f5f5f5",
            cursor="hand2"
        )
        next_btn.pack()
        self.next_month_btn = next_btn
        self.next_month_btn.bind("<Button-1>", lambda e: self.go_to_next_month())

        # PREV BUTTON
        prev_btn = tk.Label(
            nav_frame,
            text="← Prev Month",
            font=("Segoe UI", 11, "bold"),
            fg="#004aad",
            bg="#f5f5f5",
            cursor="hand2"
        )
        prev_btn.pack(side="left", padx=10)
        self.prev_month_btn = prev_btn
        self.prev_month_btn.bind("<Button-1>", lambda e: self.go_to_prev_month())

        # -------------------------------------------------------
        # CLOSE CALENDAR BUTTON
        # -------------------------------------------------------
        close_cal_btn = tk.Label(
            top_bar,
            text="❌  Close Calendar",
            font=("Segoe UI", 11, "bold"),
            fg="#000000",
            bg="#f5f5f5",
            cursor="hand2"
        )
        close_cal_btn.pack(side="right", padx=30)

        def close_calendar_via_button(event=None):
            """Close calendar exactly as if window X was clicked."""
            try:
                self.calendar_window.destroy()
            except:
                pass

            self.calendar_window = None
            self.calendar_grid_frame = None

            # Close entire app (same as WM_DELETE)
            try:
                self.root.destroy()
            except:
                pass


        close_cal_btn.bind("<Button-1>", close_calendar_via_button)
        close_cal_btn.bind("<Enter>", lambda e: close_cal_btn.config(fg="#444444"))
        close_cal_btn.bind("<Leave>", lambda e: close_cal_btn.config(fg="#000000"))

        # -------------------------------------------------------
        # BACK TO SCHEDULER BUTTON
        # -------------------------------------------------------
        back_btn = tk.Label(
            top_bar,
            text="← Back to Scheduler",
            font=("Segoe UI", 11, "bold"),
            fg="#004aad",
            bg="#f5f5f5",
            cursor="hand2"
        )
        back_btn.pack(side="right", padx=(10, 0))

        def back_to_scheduler(event=None):
            try:
                self.calendar_window.withdraw()  # Hide calendar
            except:
                pass

            try:
                self.root.deiconify()  # Show scheduler again
            except:
                pass

        back_btn.bind("<Button-1>", back_to_scheduler)
        back_btn.bind("<Enter>", lambda e: back_btn.config(fg="#1a5cff"))
        back_btn.bind("<Leave>", lambda e: back_btn.config(fg="#004aad"))


        # -------------------------------------------------------
        # ADD POST BUTTON
        # -------------------------------------------------------
        add_post_btn = tk.Label(
            top_bar,
            text="➕ Add Post",
            font=("Segoe UI", 11, "bold"),
            fg="#004aad",
            bg="#f5f5f5",
            cursor="hand2"
        )
        add_post_btn.pack_forget()
        add_post_btn.bind("<Enter>", lambda e: add_post_btn.config(fg="#1a5cff"))
        add_post_btn.bind("<Leave>", lambda e: add_post_btn.config(fg="#004aad"))
        add_post_btn.bind("<Button-1>", lambda e: self.open_add_post_modal())

        # -------------------------------------------------------
        # SHOW/HIDE MONTH NAV BUTTONS
        # -------------------------------------------------------
        if len(self.month_list) <= 1:
            self.prev_month_btn.pack_forget()
            self.next_month_btn.pack_forget()
        else:
            if self.month_index == 0:
                self.prev_month_btn.pack_forget()
            if self.month_index == len(self.month_list) - 1:
                self.next_month_btn.pack_forget()

        # ======================================================
        # BUILD CALENDAR GRID
        # ======================================================
        if self.calendar_grid_frame and self.calendar_grid_frame.winfo_exists():
            self.calendar_grid_frame.destroy()

        grid_frame = tk.Frame(cal, bg="#f5f5f5")
        grid_frame.grid(row=1, column=0, sticky="nsew", padx=20, pady=(0,0))
        self.calendar_grid_frame = grid_frame

             
        # Day headers
        days = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
        for col, day_name in enumerate(days):
            tk.Label(
                grid_frame,
                text=day_name,
                font=("Segoe UI", 12, "bold"),
                bg="#f5f5f5",
                fg="#333333"
            ).grid(row=0, column=col, pady=(0, 10))

        # -------------------------------------------------------
        # Render the correct number of weeks (NO extra rows)
        # -------------------------------------------------------
        first_weekday, num_days = calendar.monthrange(year, month)
        first_col = (first_weekday + 1) % 7

        # Build list of rows from Python's calendar module
        weeks = calendar.monthcalendar(year, month)

        row_index = 1  # Start below header row

        for week in weeks:
            for col, day_num in enumerate(week):

                cell = tk.Frame(
                    grid_frame,
                    bg="white",
                    highlightbackground="#cccccc",
                    highlightthickness=1
                )
                cell.grid(row=row_index, column=col, padx=5, pady=5, sticky="nsew")

                # Skip empty placeholders (0 = no day)
                if day_num == 0:
                    continue

                # Draw numbered day cell
                self.draw_day_cell(cell, year, month, day_num)

                # Preserve hover
                cell.bind(
                    "<Enter>",
                    lambda e, d=day_num, c=cell: self.on_day_hover_enter(d, e, c)
                )
                cell.bind("<Leave>", lambda e: self.on_day_hover_leave())

            row_index += 1


        # ----------------------------------------------------------
        # STEP 2 — Make calendar rows & columns stretch to fill space
        # ----------------------------------------------------------
        total_rows = len(weeks)

        # Each row expands vertically
        for r in range(1, total_rows + 1):
            grid_frame.rowconfigure(r, weight=1)

        # All 7 columns expand horizontally
        for c in range(7):
            grid_frame.columnconfigure(c, weight=1)



    def on_day_hover_enter(self, day, event, cell_widget):
        """Called when the mouse enters a calendar day cell."""
        self._last_day_cell = cell_widget
        self.handle_calendar_day_hover(day, event, cell_widget)



    def on_day_hover_leave(self):
        """
        Do NOT destroy the popup immediately.
        We simply let should_close_popup() decide later
        based on actual mouse position.
        """
        pass

    
    def handle_calendar_day_hover(self, day, event=None, cell_widget=None):
        """Open popup ONLY if this day has scheduled content, and ensure only one popup at a time."""

        if self.block_calendar_popups:
            return

        if self.suppress_popup:
            return  # Popup creation disabled while opening Edit modal


        if event is None:
            return

        # Close previous popup
        if self.active_day_popup:
            try:
                self.active_day_popup.destroy()
            except:
                pass
            self.active_day_popup = None

        year = getattr(self, "calendar_year", date.today().year)
        month = getattr(self, "calendar_month", date.today().month)

        # Load JSON
        try:
            with open(SCHEDULED_POSTS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
        except:
            return

        # Collect posts for this day
        posts_today = []
        for post in data.get("posts", []):
            try:
                ts = datetime.strptime(post["scheduled_time"], "%Y-%m-%d %H:%M:%S")
                if ts.year == year and ts.month == month and ts.day == day:
                    posts_today.append(post)
            except:
                continue

        if not posts_today:
            return

        # Open popup — now we pass cell_widget
        self.show_day_popup(event, year, month, day, cell_widget)


    def open_add_post_modal(self):
        """Modal window for creating a new scheduled post."""

        # Lock out scheduler interactions
        self.modal_open = True
        self.drag_disabled = True

        # Close leftover popup
        if hasattr(self, "active_day_popup") and self.active_day_popup:
            try:
                self.active_day_popup.destroy()
            except:
                pass
            self.active_day_popup = None

        # ---------------------------
        # CREATE MODAL WINDOW
        # ---------------------------
        modal_parent = self.calendar_window if self.calendar_window and self.calendar_window.winfo_exists() else self.root
        modal = tk.Toplevel(modal_parent)   # parent can be calendar or main scheduler
        modal.title("Add New Post")
        modal.configure(bg="#f5f5f5")

        # True modal
        modal.grab_set()
        modal.lift()
        modal.focus_force()
        modal.attributes("-topmost", True)
        modal.after(300, lambda: modal.attributes("-topmost", False))

        base_width = 1100
        base_height = 1100
        vault_width = 1280
        vault_height = 960
       
        # --- Center modal with automatic dynamic height ---
        modal.update_idletasks()

        min_height = base_height

        modal.geometry(f"{base_width}x{min_height}")

        # Now recalc center based on starting height
        screen_w = modal.winfo_screenwidth()
        screen_h = modal.winfo_screenheight()

        x = int((screen_w/2) - (base_width/2))
        y = int((screen_h/2) - (min_height/2))

        modal.geometry(f"{base_width}x{min_height}+{x}+{y}")

        modal.update_idletasks()
        modal.minsize(850, 720)
        modal.resizable(True, True)
        modal.grid_columnconfigure(0, weight=1)
        modal.grid_rowconfigure(1, weight=1)

        def resize_modal_to_layout(min_height=600, width=None):
            modal.update_idletasks()
            target_height = max(min_height, modal.winfo_reqheight())
            max_height = max(min_height, modal.winfo_screenheight() - 80)
            target_height = min(target_height, max_height)
            current_width = width or max(base_width, modal.winfo_width())
            x = int((modal.winfo_screenwidth() / 2) - (current_width / 2))
            y = max(20, int((modal.winfo_screenheight() / 2) - (target_height / 2)))
            modal.geometry(f"{current_width}x{target_height}+{x}+{y}")


        # -------------------------------------------------------
        # TITLE
        # -------------------------------------------------------
        tk.Label(
            modal,
            text="Create New Post",
            font=("Segoe UI", 14, "bold"),
            bg="#f5f5f5",
            fg="#000000"
        ).pack(pady=(10, 6))

        post_to_row = tk.LabelFrame(
            modal,
            text="Post Settings",
            bg="#ffffff",
            fg="#111111",
            font=("Segoe UI", 10, "bold"),
            padx=12,
            pady=8
        )
        post_to_row.pack(fill="x", padx=20, pady=(0, 8))

        tk.Label(
            post_to_row,
            text="Post To:",
            bg="#ffffff",
            font=("Segoe UI", 11, "bold")
        ).pack(side="left")

        post_to_var = tk.StringVar(value="main")
        post_to_menu = tb.Combobox(
            post_to_row,
            textvariable=post_to_var,
            values=POST_TO_DESTINATIONS,
            width=10,
            state="readonly"
        )
        post_to_menu.pack(side="left", padx=(8, 0))
        self.post_to_var = post_to_var

        # -------------------------------------------------------
        # MEDIA SELECT AREA
        # -------------------------------------------------------)
        media_frame = tk.LabelFrame(
            modal,
            text="Images",
            bg="#ffffff",
            fg="#111111",
            font=("Segoe UI", 10, "bold"),
            padx=12,
            pady=8
        )
        media_frame.pack(padx=20, pady=(0, 8), fill="both", expand=True)

        media_click_label = tk.Label(
            media_frame,
            text="Click to select an image\nor drag & drop one here",
            font=("Segoe UI", 10),
            bg="#ffffff",
            fg="#444444",
            justify="center"
        )
        media_click_label.pack(pady=(4, 2))

        preview_row = tk.Frame(media_frame, bg="#ffffff")
        preview_row.pack(pady=(0, 8), fill="both", expand=True)

        original_panel = tk.Frame(preview_row, bg="#ffffff")
        original_panel.pack(side="left", padx=(0, 10), fill="both", expand=True)
        teaser_panel = tk.Frame(preview_row, bg="#ffffff")
        teaser_panel.pack(side="left", padx=(10, 0), fill="both", expand=True)

        tk.Label(
            original_panel,
            text="Original",
            font=("Segoe UI", 9, "bold"),
            bg="#ffffff",
            fg="#222222"
        ).pack()
        tk.Label(
            teaser_panel,
            text="Preview",
            font=("Segoe UI", 9, "bold"),
            bg="#ffffff",
            fg="#222222"
        ).pack()

        original_container = tk.Frame(
            original_panel,
            bg="#f8f8f8",
            width=420,
            height=280,
            highlightbackground="#d0d7de",
            highlightthickness=1
        )
        original_container.pack(fill="both", expand=True)
        original_container.pack_propagate(False)

        preview_container = tk.Frame(
            teaser_panel,
            bg="#f8f8f8",
            width=420,
            height=280,
            highlightbackground="#d0d7de",
            highlightthickness=1
        )
        preview_container.pack(fill="both", expand=True)
        preview_container.pack_propagate(False)

        original_label = tk.Label(original_container, bg="#f8f8f8")
        original_label.place(relx=0.5, rely=0.5, anchor="center")
        preview_canvas = tk.Canvas(
            preview_container,
            bg="#f8f8f8",
            highlightthickness=0,
            cursor="arrow"
        )
        preview_canvas.pack(fill="both", expand=True)

        teaser_controls = tk.Frame(media_frame, bg="#ffffff")
        teaser_controls.pack(pady=(0, 4))

        tk.Label(
            teaser_controls,
            text="Blur Tool:",
            font=("Segoe UI", 9, "bold"),
            bg="#ffffff",
            fg="#222222"
        ).grid(row=0, column=0, padx=(0, 6), sticky="w")

        blur_mode_var = tk.StringVar(value="entire")
        tk.Radiobutton(
            teaser_controls,
            text="Entire Image",
            variable=blur_mode_var,
            value="entire",
            bg="#ffffff",
            font=("Segoe UI", 9)
        ).grid(row=0, column=1, padx=(0, 8), sticky="w")
        tk.Radiobutton(
            teaser_controls,
            text="Brush",
            variable=blur_mode_var,
            value="brush",
            bg="#ffffff",
            font=("Segoe UI", 9)
        ).grid(row=0, column=2, padx=(0, 18), sticky="w")
        tk.Radiobutton(
            teaser_controls,
            text="Ellipse",
            variable=blur_mode_var,
            value="ellipse",
            bg="#ffffff",
            font=("Segoe UI", 9)
        ).grid(row=0, column=3, padx=(0, 18), sticky="w")

        tk.Label(
            teaser_controls,
            text="Blur Strength:",
            font=("Segoe UI", 9, "bold"),
            bg="#ffffff",
            fg="#222222"
        ).grid(row=0, column=4, padx=(0, 6), sticky="w")

        blur_strength_var = tk.IntVar(value=40)
        blur_strength_slider = tk.Scale(
            teaser_controls,
            from_=1,
            to=80,
            orient="horizontal",
            variable=blur_strength_var,
            length=150,
            showvalue=True,
            bg="#ffffff",
            highlightthickness=0
        )
        blur_strength_slider.grid(row=0, column=5, sticky="w")

        paint_controls = tk.Frame(media_frame, bg="#ffffff")
        paint_controls.pack(pady=(0, 4))

        brush_size_label = tk.Label(
            paint_controls,
            text="Brush Size:",
            font=("Segoe UI", 9, "bold"),
            bg="#ffffff",
            fg="#222222"
        )
        brush_size_label.grid(row=0, column=0, padx=(0, 6), sticky="w")

        brush_size_var = tk.IntVar(value=60)
        brush_size_slider = tk.Scale(
            paint_controls,
            from_=1,
            to=200,
            orient="horizontal",
            variable=brush_size_var,
            length=180,
            showvalue=True,
            bg="#ffffff",
            highlightthickness=0
        )
        brush_size_slider.grid(row=0, column=1, padx=(0, 12), sticky="w")

        show_mask_var = tk.BooleanVar(value=False)
        tk.Button(paint_controls, text="Undo", width=8, command=lambda: undo_stroke()).grid(row=0, column=2, padx=(0, 6))
        tk.Button(paint_controls, text="Clear", width=8, command=lambda: clear_mask()).grid(row=0, column=3, padx=(0, 6))
        tk.Button(paint_controls, text="Delete", width=8, command=lambda: delete_selected_ellipse()).grid(row=0, column=4, padx=(0, 6))
        tk.Checkbutton(
            paint_controls,
            text="Show Mask",
            variable=show_mask_var,
            bg="#ffffff",
            font=("Segoe UI", 9),
            command=lambda: refresh_teaser_preview()
        ).grid(row=0, column=5, sticky="w")

        selected_media_path = {
            "path": None,
            "teaser_path": None,
            "mask": None,
            "strokes": [],
            "blur_objects": [],
            "ellipses": [],
            "selected_ellipse": None,
            "ellipse_drag": None,
            "current_stroke": None,
            "preview_image": None,
            "preview_photo": None,
            "preview_box": None,
            "brush_item": None
        }

        def preview_size(container):
            return (
                max(240, container.winfo_width() - 18),
                max(180, container.winfo_height() - 18)
            )

        def make_fit_photo(file, max_size):
            img = Image.open(file)
            img.thumbnail(max_size, Image.LANCZOS)
            return ImageTk.PhotoImage(img)

        def is_vault_destination():
            return post_to_var.get() == "vault"

        def effective_teaser_style():
            if not is_vault_destination():
                return "original"
            return "object_blur" if blur_mode_var.get() in {"brush", "ellipse"} else "blur"

        def refresh_original_preview(*args):
            if not selected_media_path["path"]:
                return
            try:
                original_img = make_fit_photo(
                    selected_media_path["path"],
                    preview_size(original_container)
                )
                original_label.config(image=original_img, text="")
                original_label.image = original_img
            except Exception as e:
                original_label.config(text="Preview Error", fg="red")
                original_label.image = None
                print("Preview error:", e)

        def refresh_teaser_preview(*args):
            if not selected_media_path["path"]:
                return

            style = effective_teaser_style()
            blur_strength_slider.config(state="normal" if is_vault_destination() and style in {"blur", "object_blur"} else "disabled")

            try:
                rebuild_blur_objects()
                rendered = render_teaser_image(
                    selected_media_path["path"],
                    style=style,
                    blur_strength=blur_strength_var.get(),
                    blur_mask=selected_media_path.get("mask"),
                    blur_objects=selected_media_path.get("blur_objects"),
                    show_mask=show_mask_var.get() and style == "object_blur"
                )
                selected_media_path["preview_image"] = rendered

                max_w, max_h = preview_size(preview_canvas)
                display = rendered.copy()
                display.thumbnail((max_w, max_h), Image.LANCZOS)
                photo = ImageTk.PhotoImage(display)
                selected_media_path["preview_photo"] = photo

                canvas_w = max(1, preview_canvas.winfo_width())
                canvas_h = max(1, preview_canvas.winfo_height())
                left = (canvas_w - display.width) // 2
                top = (canvas_h - display.height) // 2
                selected_media_path["preview_box"] = (left, top, display.width, display.height)

                preview_canvas.delete("all")
                preview_canvas.create_image(left, top, anchor="nw", image=photo)
                draw_ellipse_overlays()
            except Exception as e:
                preview_canvas.delete("all")
                preview_canvas.create_text(
                    max(1, preview_canvas.winfo_width() // 2),
                    max(1, preview_canvas.winfo_height() // 2),
                    text="Preview Error",
                    fill="red"
                )
                print("Teaser preview error:", e)

        def canvas_to_image_point(x, y):
            box = selected_media_path.get("preview_box")
            if not box or not selected_media_path.get("mask"):
                return None

            left, top, width, height = box
            if width <= 0 or height <= 0:
                return None
            if x < left or y < top or x > left + width or y > top + height:
                return None

            mask = selected_media_path["mask"]
            image_x = int((x - left) * mask.width / width)
            image_y = int((y - top) * mask.height / height)
            return (
                max(0, min(mask.width - 1, image_x)),
                max(0, min(mask.height - 1, image_y)),
            )

        def image_to_canvas_point(x, y):
            box = selected_media_path.get("preview_box")
            mask = selected_media_path.get("mask")
            if not box or not mask:
                return (x, y)
            left, top, width, height = box
            return (
                left + x * width / max(1, mask.width),
                top + y * height / max(1, mask.height),
            )

        def rebuild_blur_objects():
            objects = []
            for stroke in selected_media_path.get("strokes", []):
                objects.append({"type": "brush", "points": stroke})
            current_stroke = selected_media_path.get("current_stroke")
            if current_stroke:
                objects.append({"type": "brush", "points": current_stroke})
            for ellipse in selected_media_path.get("ellipses", []):
                objects.append({"type": "ellipse", "id": ellipse["id"], "bbox": ellipse["bbox"]})
            selected_media_path["blur_objects"] = objects

        def draw_ellipse_overlays():
            if blur_mode_var.get() != "ellipse" or not is_vault_destination():
                return

            selected_id = selected_media_path.get("selected_ellipse")
            if not selected_id:
                return

            for ellipse in selected_media_path.get("ellipses", []):
                if ellipse["id"] != selected_id:
                    continue

                x1, y1, x2, y2 = ellipse["bbox"]
                cx1, cy1 = image_to_canvas_point(x1, y1)
                cx2, cy2 = image_to_canvas_point(x2, y2)
                preview_canvas.create_oval(
                    cx1, cy1, cx2, cy2,
                    outline="#2f80ed",
                    width=2,
                    tags=("ellipse_overlay",)
                )
                for hx, hy in ((cx1, cy1), (cx2, cy1), (cx1, cy2), (cx2, cy2)):
                    preview_canvas.create_rectangle(
                        hx - 4, hy - 4, hx + 4, hy + 4,
                        fill="#ffffff",
                        outline="#2f80ed",
                        tags=("ellipse_overlay", "handle")
                    )

        def find_ellipse_hit(event):
            point = canvas_to_image_point(event.x, event.y)
            if point is None:
                return (None, None)
            x, y = point
            handle_tolerance = 10

            for ellipse in reversed(selected_media_path.get("ellipses", [])):
                x1, y1, x2, y2 = ellipse["bbox"]
                corners = {
                    "nw": (x1, y1),
                    "ne": (x2, y1),
                    "sw": (x1, y2),
                    "se": (x2, y2),
                }
                for handle, (hx, hy) in corners.items():
                    if abs(x - hx) <= handle_tolerance and abs(y - hy) <= handle_tolerance:
                        return (ellipse, handle)

                if x1 <= x <= x2 and y1 <= y <= y2:
                    return (ellipse, "move")

            return (None, None)

        def paint_point(image_point):
            if image_point is None or selected_media_path.get("mask") is None:
                return

            radius = max(1, int(brush_size_var.get()) // 2)
            x, y = image_point
            draw = ImageDraw.Draw(selected_media_path["mask"])
            draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=255)
            current = selected_media_path.get("current_stroke")
            if current is not None:
                current.append((x, y, radius))

        def update_brush_cursor(event=None):
            if not is_vault_destination() or blur_mode_var.get() != "brush":
                preview_canvas.delete("brush")
                return

            if event is None:
                return

            box = selected_media_path.get("preview_box")
            if not box:
                return

            left, top, width, height = box
            if event.x < left or event.y < top or event.x > left + width or event.y > top + height:
                preview_canvas.delete("brush")
                return

            scale = width / max(1, selected_media_path["mask"].width) if selected_media_path.get("mask") else 1
            diameter = max(2, int(brush_size_var.get() * scale))
            radius = diameter // 2
            preview_canvas.delete("brush")
            preview_canvas.create_oval(
                event.x - radius,
                event.y - radius,
                event.x + radius,
                event.y + radius,
                outline="#ffffff",
                width=2,
                tags="brush"
            )
            preview_canvas.create_oval(
                event.x - radius,
                event.y - radius,
                event.x + radius,
                event.y + radius,
                outline="#111111",
                width=1,
                tags="brush"
            )

        def start_stroke(event):
            if not is_vault_destination():
                return

            if blur_mode_var.get() == "ellipse":
                point = canvas_to_image_point(event.x, event.y)
                if point is None:
                    return
                hit, action = find_ellipse_hit(event)
                if hit:
                    selected_media_path["selected_ellipse"] = hit["id"]
                    selected_media_path["ellipse_drag"] = {
                        "id": hit["id"],
                        "action": action,
                        "start": point,
                        "bbox": list(hit["bbox"]),
                        "created": False,
                    }
                else:
                    if selected_media_path.get("selected_ellipse"):
                        selected_media_path["selected_ellipse"] = None
                        selected_media_path["ellipse_drag"] = None
                        refresh_teaser_preview()
                        return

                    ellipse = {
                        "id": str(uuid.uuid4()),
                        "bbox": [point[0], point[1], point[0], point[1]],
                    }
                    selected_media_path["ellipses"].append(ellipse)
                    selected_media_path["selected_ellipse"] = ellipse["id"]
                    selected_media_path["ellipse_drag"] = {
                        "id": ellipse["id"],
                        "action": "se",
                        "start": point,
                        "bbox": list(ellipse["bbox"]),
                        "created": True,
                    }
                refresh_teaser_preview()
                return

            if blur_mode_var.get() != "brush":
                return
            point = canvas_to_image_point(event.x, event.y)
            if point is None:
                return
            selected_media_path["current_stroke"] = []
            paint_point(point)
            refresh_teaser_preview()
            update_brush_cursor(event)

        def drag_stroke(event):
            if blur_mode_var.get() == "ellipse" and selected_media_path.get("ellipse_drag"):
                point = canvas_to_image_point(event.x, event.y)
                if point is None:
                    return
                drag = selected_media_path["ellipse_drag"]
                ellipse = next((e for e in selected_media_path["ellipses"] if e["id"] == drag["id"]), None)
                if not ellipse:
                    return
                x1, y1, x2, y2 = drag["bbox"]
                sx, sy = drag["start"]
                px, py = point
                action = drag["action"]
                if action == "move":
                    dx, dy = px - sx, py - sy
                    new_bbox = [x1 + dx, y1 + dy, x2 + dx, y2 + dy]
                else:
                    new_bbox = [x1, y1, x2, y2]
                    if "n" in action:
                        new_bbox[1] = py
                    if "s" in action:
                        new_bbox[3] = py
                    if "w" in action:
                        new_bbox[0] = px
                    if "e" in action:
                        new_bbox[2] = px
                nx1, ny1, nx2, ny2 = new_bbox
                ellipse["bbox"] = [
                    min(nx1, nx2),
                    min(ny1, ny2),
                    max(nx1, nx2),
                    max(ny1, ny2),
                ]
                refresh_teaser_preview()
                return

            if selected_media_path.get("current_stroke") is None:
                update_brush_cursor(event)
                return
            point = canvas_to_image_point(event.x, event.y)
            paint_point(point)
            refresh_teaser_preview()
            update_brush_cursor(event)

        def end_stroke(event=None):
            ellipse_drag = selected_media_path.get("ellipse_drag")
            if ellipse_drag and ellipse_drag.get("created"):
                selected_media_path["selected_ellipse"] = None
                refresh_teaser_preview()
            selected_media_path["ellipse_drag"] = None
            stroke = selected_media_path.get("current_stroke")
            if stroke:
                selected_media_path["strokes"].append(stroke)
            selected_media_path["current_stroke"] = None

        def rebuild_mask_from_strokes():
            if not selected_media_path.get("path"):
                return
            with Image.open(selected_media_path["path"]) as img:
                selected_media_path["mask"] = Image.new("L", img.size, 0)
            draw = ImageDraw.Draw(selected_media_path["mask"])
            for stroke in selected_media_path["strokes"]:
                for x, y, radius in stroke:
                    draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=255)

        def undo_stroke():
            if selected_media_path["strokes"]:
                selected_media_path["strokes"].pop()
                rebuild_mask_from_strokes()
                refresh_teaser_preview()

        def clear_mask():
            if selected_media_path.get("mask") is not None:
                selected_media_path["strokes"].clear()
                selected_media_path["ellipses"].clear()
                selected_media_path["selected_ellipse"] = None
                selected_media_path["mask"] = Image.new("L", selected_media_path["mask"].size, 0)
                refresh_teaser_preview()

        def delete_selected_ellipse():
            selected_id = selected_media_path.get("selected_ellipse")
            if not selected_id:
                return
            selected_media_path["ellipses"] = [
                ellipse for ellipse in selected_media_path["ellipses"]
                if ellipse["id"] != selected_id
            ]
            selected_media_path["selected_ellipse"] = None
            refresh_teaser_preview()
        
        # -------------------------------------------------------
        # Fixed thumbnail; preserve aspect ratio inside the preview frame.
        # -------------------------------------------------------
        def set_selected_media(file):
            allowed_exts = {".png", ".jpg", ".jpeg"}
            ext = os.path.splitext(file)[1].lower()
            if ext not in allowed_exts:
                messagebox.showerror("Unsupported File", "Please choose a PNG, JPG, or JPEG image.")
                return

            selected_media_path["path"] = file
            with Image.open(file) as img:
                selected_media_path["mask"] = Image.new("L", img.size, 0)
            selected_media_path["strokes"].clear()
            selected_media_path["ellipses"].clear()
            selected_media_path["blur_objects"].clear()
            selected_media_path["selected_ellipse"] = None
            selected_media_path["ellipse_drag"] = None
            selected_media_path["current_stroke"] = None

            refresh_original_preview()
            refresh_teaser_preview()

        def choose_media():
            file = filedialog.askopenfilename(
                title="Select image",
                filetypes=[("Image files", "*.png *.jpg *.jpeg")]
            )
            if file:
                set_selected_media(file)

        def drop_media(event):
            files = media_frame.tk.splitlist(event.data)
            if files:
                set_selected_media(files[0])

        media_frame.bind("<Button-1>", lambda e: choose_media())
        media_click_label.bind("<Button-1>", lambda e: choose_media())
        original_label.bind("<Button-1>", lambda e: choose_media())
        blur_mode_var.trace_add("write", lambda *_: refresh_teaser_mode())
        blur_strength_slider.config(command=lambda value: refresh_teaser_preview())
        blur_strength_slider.config(state="disabled")
        brush_size_slider.config(command=lambda value: refresh_teaser_preview())
        preview_canvas.bind("<Enter>", update_brush_cursor)
        preview_canvas.bind("<Motion>", update_brush_cursor)
        preview_canvas.bind("<Leave>", lambda event: preview_canvas.delete("brush"))
        preview_canvas.bind("<ButtonPress-1>", start_stroke)
        preview_canvas.bind("<B1-Motion>", drag_stroke)
        preview_canvas.bind("<ButtonRelease-1>", end_stroke)
        original_container.bind("<Configure>", lambda event: refresh_original_preview())
        preview_container.bind("<Configure>", lambda event: refresh_teaser_preview())

        def refresh_teaser_mode():
            if blur_mode_var.get() == "brush" and is_vault_destination():
                preview_canvas.config(cursor="none")
                brush_size_label.grid()
                brush_size_slider.grid()
                if not paint_controls.winfo_ismapped():
                    paint_controls.pack(pady=(0, 4))
            elif blur_mode_var.get() == "ellipse" and is_vault_destination():
                preview_canvas.config(cursor="crosshair")
                brush_size_label.grid_remove()
                brush_size_slider.grid_remove()
                if not paint_controls.winfo_ismapped():
                    paint_controls.pack(pady=(0, 4))
            else:
                preview_canvas.config(cursor="arrow")
                brush_size_label.grid()
                brush_size_slider.grid()
                paint_controls.pack_forget()
                preview_canvas.delete("brush")
            if blur_mode_var.get() != "ellipse":
                selected_media_path["selected_ellipse"] = None
            refresh_teaser_preview()

        def refresh_teaser_visibility(*args):
            if is_vault_destination():
                if not teaser_panel.winfo_ismapped():
                    teaser_panel.pack(side="left", padx=(10, 0), fill="both", expand=True)
                if not teaser_controls.winfo_ismapped():
                    teaser_controls.pack(pady=(0, 4))
                refresh_teaser_mode()
                refresh_teaser_preview()
            else:
                teaser_panel.pack_forget()
                teaser_controls.pack_forget()
                paint_controls.pack_forget()
                preview_canvas.delete("all")
                refresh_original_preview()

        post_to_var.trace_add("write", refresh_teaser_visibility)

        for widget in (
            media_frame,
            media_click_label,
            original_container,
            original_label,
            preview_container,
            preview_canvas
        ):
            widget.drop_target_register(DND_FILES)
            widget.dnd_bind("<<Drop>>", drop_media)

        # -------------------------------------------------------
        # CAPTION INPUT
        # -------------------------------------------------------
        content_frame = tk.LabelFrame(
            modal,
            text="Content",
            bg="#ffffff",
            fg="#111111",
            font=("Segoe UI", 10, "bold"),
            padx=12,
            pady=8
        )
        content_frame.pack(fill="x", padx=20, pady=(0, 8))

        tk.Label(
            content_frame, text="Caption:", bg="#ffffff", fg="#000000",
            font=("Segoe UI", 11, "bold")
        ).pack(anchor="w")

        caption_box = tk.Text(content_frame, width=60, height=3, font=("Segoe UI", 10), wrap="word")
        caption_box.pack(fill="x", pady=(4, 0))

        # -------------------------------------------------------
        # CTA SECTION
        # -------------------------------------------------------
        cta_frame = tk.LabelFrame(
            modal,
            text="CTA",
            bg="#ffffff",
            fg="#111111",
            font=("Segoe UI", 10, "bold"),
            padx=12,
            pady=8
        )
        cta_frame.pack(fill="x", padx=20, pady=(0, 8))

        include_cta = tk.BooleanVar()
        cta_checkbox = tk.Checkbutton(
            cta_frame,
            text="Include CTA button",
            variable=include_cta,
            bg="#ffffff",
            font=("Segoe UI", 10)
        )
        cta_checkbox.pack(anchor="w", pady=(0, 4))

        cta_container = tk.Frame(cta_frame, bg="#ffffff")
        cta_container.pack(fill="x")
        cta_container.grid_columnconfigure(3, weight=1)

        cta_dest_var = tk.StringVar(value="dm")
        url_var = tk.StringVar()
        cta_entry_var = tk.StringVar()

        dest_label = tk.Label(cta_container, text="Destination:",
                            bg="#ffffff", font=("Segoe UI", 10, "bold"))
        dest_menu = tb.Combobox(
            cta_container,
            textvariable=cta_dest_var,
            values=CTA_DESTINATIONS,
            width=10,
            state="readonly"
        )
        url_label = tk.Label(cta_container, text="URL:", bg="#ffffff",
                            font=("Segoe UI", 10, "bold"))
        url_entry = ttk.Entry(cta_container, textvariable=url_var, width=42)

        btn_text_label = tk.Label(cta_container, text="Button Text:",
                                bg="#ffffff", font=("Segoe UI", 10, "bold"))
        cta_entry = ttk.Entry(cta_container, textvariable=cta_entry_var, width=30)

        def refresh_cta_ui(*args):
            for w in cta_container.winfo_children():
                w.grid_remove()

            if is_vault_destination():
                if not include_cta.get():
                    include_cta.set(True)
                if cta_dest_var.get() != "custom":
                    cta_dest_var.set("custom")
                url_label.config(text="Media Link:")
                url_label.grid(row=0, column=0, sticky="w", pady=2)
                url_entry.grid(row=0, column=1, columnspan=3, padx=5, sticky="ew")
                btn_text_label.grid(row=1, column=0, sticky="w", pady=2)
                cta_entry.grid(row=1, column=1, columnspan=3, padx=5, sticky="ew")
                url_entry.config(state="normal")
                return

            url_label.config(text="URL:")
            if include_cta.get():
                dest_label.grid(row=0, column=0, sticky="w", pady=2)
                dest_menu.grid(row=0, column=1, padx=5)
                url_label.grid(row=0, column=2, sticky="w")
                url_entry.grid(row=0, column=3, padx=5, sticky="ew")
                btn_text_label.grid(row=1, column=0, sticky="w", pady=2)
                cta_entry.grid(row=1, column=1, columnspan=3, padx=5, sticky="ew")

                if cta_dest_var.get() == "dm":
                    if cta_entry_var.get().strip() in AUTO_CTA_BUTTON_TEXTS:
                        cta_entry_var.set("")
                    url_var.set(get_cta_destination_url("dm"))
                    url_entry.config(state="readonly")
                elif cta_dest_var.get() == "fanvue":
                    if cta_entry_var.get().strip() in AUTO_CTA_BUTTON_TEXTS:
                        cta_entry_var.set("")
                    url_var.set(get_cta_destination_url("fanvue"))
                    url_entry.config(state="readonly")
                elif cta_dest_var.get() == "vault":
                    url_var.set(get_cta_destination_url("vault"))
                    if not cta_entry_var.get().strip() or cta_entry_var.get().strip() in AUTO_CTA_BUTTON_TEXTS:
                        cta_entry_var.set(CONTENT_VAULT_BUTTON_TEXT)
                    url_entry.config(state="readonly")
                elif cta_dest_var.get() == "main":
                    url_var.set(get_cta_destination_url("main"))
                    if not cta_entry_var.get().strip() or cta_entry_var.get().strip() in AUTO_CTA_BUTTON_TEXTS:
                        cta_entry_var.set(MAIN_CHANNEL_BUTTON_TEXT)
                    url_entry.config(state="readonly")
                else:
                    if cta_entry_var.get().strip() in AUTO_CTA_BUTTON_TEXTS:
                        cta_entry_var.set("")
                    url_var.set("")
                    url_entry.config(state="normal")

        include_cta.trace_add("write", refresh_cta_ui)
        cta_dest_var.trace_add("write", refresh_cta_ui)
        refresh_cta_ui()

        # 🔗 Wire CTA controls into instance so post_now_action can see them
        self.cta_enabled_var = include_cta
        self.cta_destination_var = cta_dest_var
        self.cta_label_entry = cta_entry
        self.cta_value_entry = url_entry

        # -------------------------------------------------------
        # FAST DATE INPUT
        # -------------------------------------------------------
        schedule_frame = tk.LabelFrame(
            modal,
            text="Scheduling",
            bg="#ffffff",
            fg="#111111",
            font=("Segoe UI", 10, "bold"),
            padx=12,
            pady=8
        )
        schedule_frame.pack(fill="x", padx=20, pady=(0, 8))
        schedule_frame.grid_columnconfigure(0, weight=1)
        schedule_frame.grid_columnconfigure(1, weight=1)

        tk.Label(
            schedule_frame, text="Schedule Date (MM/DD):", bg="#ffffff",
            fg="#000000", font=("Segoe UI", 11, "bold")
        ).grid(row=0, column=0, sticky="w", padx=(0, 14))

        date_entry = ttk.Entry(schedule_frame, width=18)
        date_entry.grid(row=1, column=0, sticky="ew", padx=(0, 14), pady=(4, 0))
        date_entry.insert(0, "MM/DD")
        date_entry.config(foreground="gray")

        def date_focus_in(event=None):
            if date_entry.get() == "MM/DD":
                date_entry.delete(0, tk.END)
                date_entry.config(foreground="black")

        def normalize_date(event=None):
            raw = date_entry.get().strip()
            if raw in ("", "MM/DD"):
                return
            raw = raw.replace("-", "").replace(".", "").replace(" ", "")

            if raw.isdigit():
                if len(raw) == 3:
                    raw = f"{raw[0]}/{raw[1:]}"
                elif len(raw) == 4:
                    raw = f"{raw[:2]}/{raw[2:]}"
                else:
                    messagebox.showerror("Invalid Date", "Use MM/DD")
                    return

            try:
                month, day = map(int, raw.split("/"))
                today = datetime.today().date()
                year = today.year
                candidate = datetime(year, month, day).date()
                if candidate < today:
                    candidate = datetime(year + 1, month, day).date()

                final = candidate.strftime("%m/%d/%Y")
                date_entry.delete(0, tk.END)
                date_entry.insert(0, final)
                date_entry.config(foreground="black")
            except:
                messagebox.showerror("Invalid Date", "Use MM/DD")

        date_entry.bind("<FocusIn>", date_focus_in)
        date_entry.bind("<FocusOut>", normalize_date)

        # -------------------------------------------------------
        # FAST TIME INPUT
        # -------------------------------------------------------
        tk.Label(
            schedule_frame,
            text="Schedule Time:",
            bg="#ffffff", fg="#000000",
            font=("Segoe UI", 11, "bold")
        ).grid(row=0, column=1, sticky="w")

        time_entry = ttk.Entry(schedule_frame, width=20)
        time_entry.grid(row=1, column=1, sticky="ew", pady=(4, 0))
        time_entry.insert(0, "HHMM or H:MM AM/PM")
        time_entry.config(foreground="gray")

        tk.Label(
            schedule_frame,
            text="Examples: 930, 4p, 1430, 09:30pm",
            bg="#ffffff",
            fg="#666666",
            font=("Segoe UI", 9)
        ).grid(row=2, column=0, columnspan=2, sticky="w", pady=(8, 0))

        def time_focus_in(event=None):
            if time_entry.get().startswith("HH"):
                time_entry.delete(0, tk.END)
                time_entry.config(foreground="black")

        
        def normalize_time(event=None):
            raw = time_entry.get().strip().lower().replace(" ", "")
            if raw == "" or raw.startswith("hhmm"):
                return

            original = raw  # backup

            # ---------------------------------------------------------
            # 0. Detect explicit AM/PM FIRST (remove markers temporarily)
            # ---------------------------------------------------------
            explicit_pm = False
            explicit_am = False

            if raw.endswith("pm"):
                explicit_pm = True
                raw = raw[:-2]
            elif raw.endswith("p"):
                explicit_pm = True
                raw = raw[:-1]
            elif raw.endswith("am"):
                explicit_am = True
                raw = raw[:-2]
            elif raw.endswith("a"):
                explicit_am = True
                raw = raw[:-1]

            # ---------------------------------------------------------
            # 1. HANDLE MILITARY TIME (0000–2359 OR with colon → 21:30)
            # ---------------------------------------------------------
            # Case A: #### (e.g., 1430)
            if raw.isdigit() and len(raw) == 4:
                hour = int(raw[:2])
                minute = int(raw[2:])

                if 0 <= hour <= 23 and 0 <= minute <= 59:
                    # Convert to 12h
                    suffix = "pm" if hour >= 12 else "am"
                    hour12 = hour % 12
                    if hour12 == 0:
                        hour12 = 12

                    raw = f"{hour12}:{minute:02d}{suffix}"

                    # Force explicit
                    if explicit_pm:
                        raw = f"{hour12}:{minute:02d}pm"
                    if explicit_am:
                        raw = f"{hour12}:{minute:02d}am"

                else:
                    messagebox.showerror("Invalid Time", "Invalid military time.")
                    time_entry.delete(0, tk.END)
                    time_entry.insert(0, original)
                    return

            # Case B: H:MM or HH:MM military (e.g., 21:30)
            elif ":" in raw and all(part.isdigit() for part in raw.split(":")):
                try:
                    hour, minute = map(int, raw.split(":"))

                    if 0 <= hour <= 23 and 0 <= minute <= 59:
                        suffix = "pm" if hour >= 12 else "am"
                        hour12 = hour % 12
                        if hour12 == 0:
                            hour12 = 12

                        raw = f"{hour12}:{minute:02d}{suffix}"

                        if explicit_pm:
                            raw = f"{hour12}:{minute:02d}pm"
                        if explicit_am:
                            raw = f"{hour12}:{minute:02d}am"
                    else:
                        raise ValueError
                except:
                    messagebox.showerror("Invalid Time", "Use valid time like 930, 1430, 21:30, 4p, 09:30 PM")
                    time_entry.delete(0, tk.END)
                    time_entry.insert(0, original)
                    return

            # ---------------------------------------------------------
            # 2. PURE DIGITS (1, 12, 930)
            # ---------------------------------------------------------
            elif raw.isdigit():
                num = raw

                # → 1-digit (5 → 5:00)
                if len(num) == 1:
                    raw = f"{num}:00"

                # → 2-digit (10 → 10:00)
                elif len(num) == 2:
                    raw = f"{num}:00"

                # → 3-digit (930 → 9:30)
                elif len(num) == 3:
                    raw = f"{num[0]}:{num[1:]}"

                else:
                    messagebox.showerror("Invalid Time", "Use formats like 930, 1430, 21:30, 4p, 09:30 PM")
                    time_entry.delete(0, tk.END)
                    time_entry.insert(0, original)
                    return

                # Smart guess AM/PM if none given
                if not explicit_am and not explicit_pm:
                    hour_val = int(raw.split(":")[0])
                    if hour_val == 0:
                        raw += "am"
                    elif hour_val < 7:
                        raw += "pm"   # evening guess
                    elif hour_val <= 11:
                        raw += "am"
                    elif hour_val == 12:
                        raw += "pm"

            # ---------------------------------------------------------
            # 3. Cases like “4p”, “7a” (explicit detected earlier)
            # ---------------------------------------------------------
            if (explicit_am or explicit_pm) and ":" not in raw:
                raw = f"{raw}:00"
                raw += "am" if explicit_am else "pm"

            # ---------------------------------------------------------
            # 4. Ensure proper suffix
            # ---------------------------------------------------------
            if raw.endswith("a"):
                raw += "m"
            if raw.endswith("p"):
                raw += "m"

            # ---------------------------------------------------------
            # 5. FINAL PARSE / FORMAT
            # ---------------------------------------------------------
            try:
                parsed = datetime.strptime(raw, "%I:%M%p")
                formatted = parsed.strftime("%I:%M %p")

                time_entry.delete(0, tk.END)
                time_entry.insert(0, formatted)
                time_entry.config(foreground="black")

            except:
                messagebox.showerror("Invalid Time", "Use formats like 930, 4p, 1430, 21:30, 09:30 PM")
                time_entry.delete(0, tk.END)
                time_entry.insert(0, original)



        def time_focus_in(event=None):
            if time_entry.get().startswith("HH"):
                time_entry.delete(0, tk.END)
                time_entry.config(foreground="black")


        time_entry.bind("<FocusIn>", time_focus_in)
        time_entry.bind("<FocusOut>", normalize_time)


        # # -------------------------------------------------------
        # # POST NOW OPTION  (unchanged)
        # # -------------------------------------------------------
        # post_now_var = tk.BooleanVar()
        # tk.Checkbutton(
        #     modal,
        #     text="Post Now (skip scheduling)",
        #     variable=post_now_var,
        #     bg="#f5f5f5",
        #     font=("Segoe UI", 10)
        # ).pack(anchor="w", padx=20, pady=(10, 5))


        # -------------------------------------------------------
        # SAVE POST (Updated — post_now_var removed)
        # -------------------------------------------------------
        def save_post():
            if not selected_media_path["path"]:
                messagebox.showerror("Error", "Please select an image.")
                return

            caption = caption_box.get("1.0", "end").strip()
            post_to = post_to_var.get()
            channel_id = get_post_channel_id(post_to)

            if post_to == "vault" and not channel_id:
                messagebox.showerror("Error", "TELEGRAM_VAULT_CHANNEL_ID is not configured.")
                return
            if post_to == "main" and not channel_id:
                messagebox.showerror("Error", "TELEGRAM_CHANNEL_ID is not configured.")
                return

            cta_flag = include_cta.get()
            cta_type = cta_dest_var.get()
            cta_value = ""
            if cta_flag:
                cta_value = get_cta_destination_url(cta_type, url_var.get())

                if cta_type == "vault" and not cta_value:
                    messagebox.showerror("Error", "TELEGRAM_CONTENT_VAULT_URL is not configured.")
                    return
                if cta_type == "main" and not cta_value:
                    messagebox.showerror("Error", "TELEGRAM_MAIN_CHANNEL_URL is not configured.")
                    return

            if cta_flag and cta_value and not cta_value.startswith(("http://", "https://", "tg://")):
                messagebox.showerror("Error", "CTA URL must start with http://, https://, or tg://.")
                return

            # (Removed post_now_var block entirely)

            date_str = date_entry.get().strip()
            time_str = time_entry.get().strip()

            if date_str in ("", "MM/DD"):
                messagebox.showerror("Error", "Please provide a date.")
                return
            if time_str.startswith("HH"):
                messagebox.showerror("Error", "Please provide a time.")
                return

            try:
                scheduled_dt = datetime.strptime(
                    f"{date_str} {time_str}", "%m/%d/%Y %I:%M %p"
                )
            except:
                messagebox.showerror("Error", "Invalid date/time format.")
                return

            teaser_style = effective_teaser_style()
            blur_strength = int(blur_strength_var.get())
            rebuild_blur_objects()
            try:
                post_image_path = generate_teaser(
                    selected_media_path["path"],
                    style=teaser_style,
                    blur_strength=blur_strength,
                    blur_mask=selected_media_path.get("mask"),
                    blur_objects=selected_media_path.get("blur_objects")
                )
            except Exception as e:
                messagebox.showerror("Error", f"Teaser generation failed:\n{e}")
                return

            # Load JSON
            try:
                with open(SCHEDULED_POSTS_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except:
                data = {"posts": []}

            # Add new post entry
            data["posts"].append({
                "persona": self.selected_persona.get(),
                "post_to": post_to,
                "channel_id": channel_id,
                "original_path": selected_media_path["path"],
                "path": post_image_path,
                "teaser_style": teaser_style,
                "blur_tool": blur_mode_var.get() if teaser_style == "object_blur" else "entire",
                "blur_strength": blur_strength,
                "brush_data": selected_media_path.get("strokes", []) if teaser_style == "object_blur" else [],
                "ellipse_objects": selected_media_path.get("ellipses", []) if teaser_style == "object_blur" else [],
                "blur_objects": selected_media_path.get("blur_objects", []) if teaser_style == "object_blur" else [],
                "blur_mask": encode_mask(selected_media_path.get("mask")) if teaser_style == "object_blur" else "",

                "caption": caption,

                # CTA fields
                "cta_enabled": cta_flag,
                "cta_label": cta_entry_var.get().strip() if cta_flag else "",
                "cta_destination_type": cta_type,
                "cta_destination_value": cta_value,

                # Schedule
                "scheduled_time": scheduled_dt.strftime("%Y-%m-%d %H:%M:%S"),

                # For calendar
                "is_video": False,
                "batch_id": "single-" + str(uuid.uuid4())
            })

            # Save JSON
            with open(SCHEDULED_POSTS_FILE, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=4)

            messagebox.showinfo("Success", "Post added to calendar.")

            self.modal_open = False
            self.drag_disabled = False
            modal.destroy()

            # Refresh calendar view
            self.silent_calendar_refresh = True
            self.open_calendar_view()
            self.silent_calendar_refresh = False


        # -------------------------------------------------------
        # BUTTONS
        # -------------------------------------------------------
        btn_frame = tk.Frame(modal, bg="#f5f5f5")

        cancel_button = tk.Button(
            btn_frame, text="Cancel", width=12,
            command=lambda: modal.destroy()
        )
        cancel_button.pack(side="left", padx=10)

        post_now_button = tk.Button(
            btn_frame,
            text="Post Now",
            width=12,
            bg="#4CAF50",
            fg="white",
            command=lambda: self._handle_post_now(
                modal,
                selected_media_path["path"],
                caption_box.get("1.0", "end"),
                effective_teaser_style(),
                int(blur_strength_var.get()),
                selected_media_path.get("mask"),
                selected_media_path.get("blur_objects")
            )
        )
        post_now_button.pack(side="left", padx=10)

        save_button = tk.Button(
            btn_frame, text="Save Post", width=12,
            command=save_post
        )
        save_button.pack(side="left", padx=10)

        layout_mode = {"current": None}
        main_cta_state = {}

        def rebuild_post_layout(*args):
            for frame in (media_frame, content_frame, cta_frame, schedule_frame, btn_frame):
                frame.pack_forget()

            if is_vault_destination():
                if layout_mode["current"] != "vault":
                    main_cta_state.update({
                        "enabled": include_cta.get(),
                        "destination": cta_dest_var.get(),
                        "url": url_var.get(),
                        "button_text": cta_entry_var.get(),
                    })
                layout_mode["current"] = "vault"
                modal.minsize(850, 600)
                original_container.config(height=430)
                preview_container.config(height=430)
                media_frame.pack(padx=20, pady=(0, 8), fill="both", expand=True)
                content_frame.pack(fill="x", padx=20, pady=(0, 8))
                cta_frame.pack(fill="x", padx=20, pady=(0, 8))
                cta_frame.config(text="Media Link")
                cta_checkbox.pack_forget()
                save_button.pack_forget()
                btn_frame.pack(side="bottom", fill="x", padx=20, pady=(0, 14))
                layout_width = vault_width
                min_layout_height = vault_height
            else:
                if layout_mode["current"] == "vault" and main_cta_state:
                    include_cta.set(main_cta_state["enabled"])
                    cta_dest_var.set(main_cta_state["destination"])
                    url_var.set(main_cta_state["url"])
                    cta_entry_var.set(main_cta_state["button_text"])
                layout_mode["current"] = "main"
                modal.minsize(850, 720)
                original_container.config(height=280)
                preview_container.config(height=280)
                media_frame.pack(padx=20, pady=(0, 8), fill="both", expand=True)
                content_frame.pack(fill="x", padx=20, pady=(0, 8))
                cta_frame.pack(fill="x", padx=20, pady=(0, 8))
                cta_frame.config(text="CTA")
                if not cta_checkbox.winfo_ismapped():
                    cta_checkbox.pack(anchor="w", pady=(0, 4), before=cta_container)
                schedule_frame.pack(fill="x", padx=20, pady=(0, 8))
                if not save_button.winfo_ismapped():
                    save_button.pack(side="left", padx=10)
                btn_frame.pack(side="bottom", fill="x", padx=20, pady=(6, 14))
                layout_width = base_width
                min_layout_height = base_height

            refresh_teaser_visibility()
            refresh_cta_ui()
            refresh_original_preview()
            resize_modal_to_layout(min_height=min_layout_height, width=layout_width)

        post_to_var.trace_add("write", rebuild_post_layout)
        rebuild_post_layout()


    # -------------------------------------------------------
    # POST NOW HANDLER (closes modal + triggers send)
    # -------------------------------------------------------
    def _handle_post_now(self, modal, media_path, caption, teaser_style="original", blur_strength=40, blur_mask=None, blur_objects=None):
        """Send post immediately to Telegram and close the modal."""

        # Clean caption
        caption = caption.strip() if caption else ""

        # Validate image
        if not media_path:
            messagebox.showerror("Error", "Please select an image.")
            return

        try:
            media_path = generate_teaser(
                media_path,
                style=teaser_style,
                blur_strength=blur_strength,
                blur_mask=blur_mask,
                blur_objects=blur_objects
            )
        except Exception as e:
            messagebox.showerror("Error", f"Teaser generation failed:\n{e}")
            return

        # Try sending via Telegram bot
        try:
            self.post_now_action(media_path, caption)
        except Exception as e:
            messagebox.showerror("Error Sending Post", str(e))
            return

        # Unlock UI
        self.modal_open = False
        self.drag_disabled = False

        # Close modal safely
        try:
            modal.destroy()
        except:
            pass

        print("✔ Post Now sent successfully!")
    
    def convert_png_to_jpg(self, png_path):
        """Convert PNG → JPEG, remove metadata, return temp JPG path."""
        im = Image.open(png_path)

        # SDXL PNGs often have transparency; remove alpha safely
        if im.mode in ("RGBA", "LA"):
            im = im.convert("RGB")
        else:
            im = im.convert("RGB")

        # Create a temp JPG file
        temp_dir = tempfile.gettempdir()
        base = os.path.basename(png_path)
        jpg_path = os.path.join(temp_dir, base + ".jpg")

        # Save clean JPEG (Telegram-safe)
        im.save(jpg_path, "JPEG", quality=90, optimize=True)

        return jpg_path

    # -------------------------------------------------------
    # POST NOW ACTION — SEND IMMEDIATELY TO TELEGRAM
    # -------------------------------------------------------
    def prepare_telegram_photo(self, image_path):
        """Return a Telegram-safe JPEG path for photo uploads."""
        img = Image.open(image_path).convert("RGB")

        max_side = 4096
        max_total = 9500
        width, height = img.size
        scale = min(max_side / max(width, height), max_total / (width + height), 1.0)

        if scale < 1.0:
            new_size = (max(1, int(width * scale)), max(1, int(height * scale)))
            img = img.resize(new_size, Image.LANCZOS)

        width, height = img.size
        if max(width, height) / max(1, min(width, height)) > 20:
            if width > height:
                new_height = max(1, int(width / 20))
                canvas = Image.new("RGB", (width, new_height), "white")
                canvas.paste(img, (0, (new_height - height) // 2))
            else:
                new_width = max(1, int(height / 20))
                canvas = Image.new("RGB", (new_width, height), "white")
                canvas.paste(img, ((new_width - width) // 2, 0))
            img = canvas

        temp_dir = tempfile.gettempdir()
        base = os.path.splitext(os.path.basename(image_path))[0]
        jpg_path = os.path.join(temp_dir, f"{base}_telegram_safe.jpg")
        img.save(jpg_path, "JPEG", quality=92, optimize=True)

        return jpg_path

    def post_now_action(self, media_path, caption):
        import os
        import json
        import requests
        from PIL import Image
        from tkinter import messagebox

        persona = self.selected_persona.get().lower()

        # ----------------------------
        # 1. Select correct token/chat
        # ----------------------------
        persona_config = self.persona_data.get(persona)
        if not persona_config:
            messagebox.showerror("Error", f"Unknown persona: {persona}")
            return

        telegram_config = persona_config.get("telegram", {})
        bot_token = telegram_config.get("bot_token") or os.getenv(telegram_config.get("bot_token_env", ""))
        post_to = self.post_to_var.get() if hasattr(self, "post_to_var") else "main"
        chat_id = get_post_channel_id(post_to)

        if post_to == "vault" and not chat_id:
            messagebox.showerror("Error", "TELEGRAM_VAULT_CHANNEL_ID is not configured.")
            return
        if post_to == "main" and not chat_id:
            messagebox.showerror("Error", "TELEGRAM_CHANNEL_ID is not configured.")
            return

        # Keep .env support as a fallback for older local setups.
        if not bot_token:
            if persona == "ava.blackthorne":
                bot_token = bot_token or os.getenv("TELEGRAM_BOT_TOKEN_AVA")

        if not bot_token or not chat_id:
            messagebox.showerror("Error", f"Bot token or channel ID missing for {persona}!")
            return

        print("DEBUG PERSONA:", persona)
        print("DEBUG POST TO:", post_to)
        print("DEBUG CHAT:", chat_id)
        print("POST NOW MEDIA:", media_path)
        print("POST NOW CAPTION:", caption)

        # ------------------------------------------------------------
        # 2. Build CTA button (if enabled)
        # ------------------------------------------------------------
        cta_enabled = self.cta_enabled_var.get()
        reply_markup = None

        if cta_enabled:
            dest = self.cta_destination_var.get()  # dm / fanvue / vault / main / custom
            btn_label = self.cta_label_entry.get().strip()
            user_url = self.cta_value_entry.get().strip()

            # Determine CTA URL
            if dest == "dm":
                final_url = get_cta_destination_url("dm")
                if not btn_label:
                    btn_label = "Message Me"

            elif dest == "fanvue":
                final_url = get_cta_destination_url("fanvue")
                if not btn_label:
                    btn_label = "See More"

            elif dest == "vault":
                final_url = get_cta_destination_url("vault")
                if not final_url:
                    messagebox.showerror("CTA Error", "TELEGRAM_CONTENT_VAULT_URL is not configured.")
                    return
                if not btn_label:
                    btn_label = CONTENT_VAULT_BUTTON_TEXT

            elif dest == "main":
                final_url = get_cta_destination_url("main")
                if not final_url:
                    messagebox.showerror("CTA Error", "TELEGRAM_MAIN_CHANNEL_URL is not configured.")
                    return
                if not btn_label:
                    btn_label = MAIN_CHANNEL_BUTTON_TEXT

            else:
                final_url = user_url
                if not btn_label:
                    btn_label = "Open Link"

            final_url = (final_url or "").strip()
            if final_url and not final_url.startswith(("http://", "https://", "tg://")):
                messagebox.showerror("CTA Error", "CTA URL must start with http://, https://, or tg://.")
                return

            button = {"text": btn_label}
            if final_url:
                button["url"] = final_url
            else:
                button["callback_data"] = "noop"

            reply_markup = {
                "inline_keyboard": [
                    [button]
                ]
            }

            print("CTA ENABLED →", reply_markup)
        else:
            print("CTA DISABLED")

        # ------------------------------------------------------------
        # 3. Convert PNG → JPG (Telegram-safe)
        # ------------------------------------------------------------
        try:
            use_path = self.prepare_telegram_photo(media_path)
            print("Prepared Telegram-safe image:", use_path)
        except Exception as e:
            messagebox.showerror("Error", f"Image preparation failed:\n{e}")
            return

        if False and media_path.lower().endswith(".png"):
            try:
                img = Image.open(media_path).convert("RGB")
                temp_jpg = os.path.join(os.path.dirname(media_path), "temp_converted.jpg")
                img.save(temp_jpg, "JPEG", quality=95)
                print("Converted PNG → JPG:", temp_jpg)
                use_path = temp_jpg
            except Exception as e:
                messagebox.showerror("Error", f"PNG→JPG conversion failed:\n{e}")
                return

        # ------------------------------------------------------------
        # 4. Single-Step Telegram Sending (Photo + Caption + CTA)
        # ------------------------------------------------------------
        send_photo_url = f"https://api.telegram.org/bot{bot_token}/sendPhoto"

        try:
            #
            # BUILD INLINE KEYBOARD FOR CTA BUTTON
            #
            reply_markup_json = None
            if reply_markup:
                # Convert Python dict into JSON string for Telegram
                reply_markup_json = json.dumps(reply_markup)

            #
            # 4A — SEND PHOTO + CAPTION + CTA (ONE MESSAGE)
            #
            with open(use_path, "rb") as photo:
                files = {"photo": photo}

                data = {
                    "chat_id": chat_id,
                    "caption": caption.strip() if caption else "",
                    "parse_mode": "HTML",
                }

                # Add CTA button if present
                if reply_markup_json:
                    data["reply_markup"] = reply_markup_json

                print("SENDING PHOTO + CAPTION + CTA...")
                print("PAYLOAD:", data)

                response = requests.post(send_photo_url, data=data, files=files)
                print("PHOTO+CTA RESPONSE:", response.text)

                if not response.ok:
                    try:
                        error_detail = response.json().get("description", response.text)
                    except Exception:
                        error_detail = response.text
                    raise RuntimeError(f"Telegram rejected the post: {error_detail}")

            messagebox.showinfo("Success", "Photo + Caption + CTA sent to Telegram!")

        except Exception as e:
            messagebox.showerror("Error Sending Post", str(e))

        finally:
            if use_path != media_path and os.path.exists(use_path):
                try:
                    os.remove(use_path)
                    print("Cleaned up temp JPG:", use_path)
                except:
                    pass


    # ---------------------------------------------------------
    # INLINE EDIT BUTTON INSIDE CALENDAR CELL  (NEW)
    # ---------------------------------------------------------
    def draw_day_cell(self, frame, year, month, day):
        """
        Draws the day number + edit icon (if posts exist).
        This replaces direct Label placement inside open_calendar_view().
        """

        # Day number label
        tk.Label(
            frame,
            text=str(day),
            bg="white",
            fg="#333333",
            font=("Segoe UI", 10, "bold")
        ).place(relx=0.1, rely=0.1, anchor="nw")

        # ---- Load JSON to check if posts exist ----
        try:
            with open(SCHEDULED_POSTS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            posts = data.get("posts", [])
        except:
            posts = []

        has_posts = False
        for p in posts:
            try:
                ts = datetime.strptime(p["scheduled_time"], "%Y-%m-%d %H:%M:%S")
                if ts.year == year and ts.month == month and ts.day == day:
                    has_posts = True
                    break
            except:
                pass

        # ---- If no posts → stop here ----
        if not has_posts:
            return

        # ---- BLUE DOT (existing behavior) ----
        dot = tk.Canvas(frame, width=10, height=10, bg="white", highlightthickness=0)
        dot.create_oval(2, 2, 8, 8, fill="#3b82f6", outline="#3b82f6")
        dot.place(relx=0.85, rely=0.18, anchor="center")

        # ---- UNICODE EDIT ICON (bottom right) ----
        edit_icon = tk.Label(
            frame,
            text="✏️",
            bg="white",
            fg="#444444",
            cursor="hand2",
            font=("Segoe UI Emoji", 12)
        )
        edit_icon.place(relx=0.10, rely=0.88, anchor="sw")

        # Bind click → open full-day editor
        edit_icon.bind("<Button-1>", lambda e: self.open_day_editor(year, month, day))
    

    def update_post_in_json(
            self,
            original_post,
            new_caption,
            new_datetime,
            post_to=None,
            channel_id=None,
            cta_data=None,
            original_path=None,
            post_path=None,
            teaser_style=None,
            blur_strength=None,
            blur_mask=None,
            blur_tool=None,
            brush_data=None,
            ellipse_objects=None,
            blur_objects=None
        ):
            """Update a single scheduled post inside scheduled_posts.json."""

            try:
                with open(SCHEDULED_POSTS_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except:
                return

            posts = data.get("posts", [])

            for p in posts:
                # Match the exact post being edited
                if (
                    p.get("path") == original_post.get("path") and
                    p.get("scheduled_time") == original_post.get("scheduled_time")
                ):
                    # ---------------------------
                    # UPDATE CORE FIELDS
                    # ---------------------------
                    p["caption"] = new_caption
                    p["scheduled_time"] = new_datetime.strftime("%Y-%m-%d %H:%M:%S")
                    p["post_to"] = post_to or p.get("post_to", "main")
                    p["channel_id"] = channel_id or get_post_channel_id(p["post_to"])
                    if original_path:
                        p["original_path"] = original_path
                    if post_path:
                        p["path"] = post_path
                    p["teaser_style"] = teaser_style or p.get("teaser_style", "original")
                    p["blur_strength"] = int(blur_strength if blur_strength is not None else p.get("blur_strength", 40))
                    if blur_mask is not None:
                        p["blur_mask"] = blur_mask
                    if blur_tool is not None:
                        p["blur_tool"] = blur_tool
                    if brush_data is not None:
                        p["brush_data"] = brush_data
                    if ellipse_objects is not None:
                        p["ellipse_objects"] = ellipse_objects
                    if blur_objects is not None:
                        p["blur_objects"] = blur_objects

                    # ---------------------------
                    # SAVE / REMOVE CTA
                    # ---------------------------
                    if cta_data and isinstance(cta_data, dict):
                        p["cta"] = cta_data
                    else:
                        p.pop("cta", None)

                    break  # stop once matched

            # Persist changes
            with open(SCHEDULED_POSTS_FILE, "w", encoding="utf-8") as f:
                json.dump({"posts": posts}, f, indent=4)



  
    def regenerate_caption_with_gpt(self, *, current_caption, image_description):
        """
        Calls GPT to regenerate an Instagram caption.
        Uses the existing caption as context and optional user guidance.
        """

        prompt_parts = []

        # Always anchor GPT to the existing caption
        if current_caption:
            prompt_parts.append(
                f"Current caption:\n{current_caption}\n\nRewrite this caption with variation, keeping it flirty, engaging, and Instagram-appropriate."
            )
        else:
            prompt_parts.append(
                "Generate a flirty, engaging Instagram-style caption."
            )

        # Optional user guidance from the text box
        if image_description:
            prompt_parts.append(
                f"Additional guidance from the user:\n{image_description}"
            )

        full_prompt = "\n\n".join(prompt_parts)

        response = self.openai_client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You write short, flirty, engaging Instagram captions. "
                        "Keep them natural, playful, and non-repetitive. "
                        "Avoid hashtags unless explicitly asked."
                    )
                },
                {
                    "role": "user",
                    "content": full_prompt
                }
            ],
            temperature=0.9,
            max_tokens=80
        )

        return response.choices[0].message.content.strip()



    def normalize_date_input(self, raw):
        """
        Convert 0101 → 01/01/<current year>
        Convert 1231 → 12/31/<current year>
        Accepts MMDD or MM/DD/YYYY
        """

        raw = raw.strip().replace("/", "")

        # Already full MMDDYYYY length? keep it
        if len(raw) == 8:
            return f"{raw[0:2]}/{raw[2:4]}/{raw[4:8]}"

        # Compact MMDD
        if len(raw) == 4:
            mm = raw[0:2]
            dd = raw[2:4]
            year = datetime.now().year
            return f"{mm}/{dd}/{year}"

        return raw  # fallback

    def normalize_time_input(self, raw):
        """
        Normalizes many common time formats:
        - 900  → 09:00 AM
        - 1530 → 03:30 PM
        - 8p   → 08:00 PM
        - 1130a → 11:30 AM
        """

        raw = raw.strip().lower().replace(":", "")

        ampm = ""
        if raw.endswith("a"):
            ampm = "AM"
            raw = raw[:-1]
        elif raw.endswith("p"):
            ampm = "PM"
            raw = raw[:-1]

        # If 1- or 2-digit hour only (e.g., "8" or "09")
        if len(raw) <= 2:
            hr = int(raw)
            return f"{hr:02d}:00 {ampm or 'AM'}"

        # 3-digit → HMM format (e.g., 930 → 9:30)
        if len(raw) == 3:
            hr = int(raw[0])
            mn = int(raw[1:3])
        else:
            # 4-digit → HHMM
            hr = int(raw[0:2])
            mn = int(raw[2:4])

        # auto-assign AM/PM if missing
        if not ampm:
            ampm = "AM" if hr < 12 else "PM"

        # Convert to 12-hour
        if hr > 12:
            hr -= 12

        return f"{hr:02d}:{mn:02d} {ampm}"

    def delete_post_from_json(self, target_post):
        """Delete a specific scheduled post from scheduled_posts.json."""
        try:
            with open(SCHEDULED_POSTS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
        except:
            return

        posts = data.get("posts", [])
        new_posts = []

        for p in posts:
            # Identify post by path + scheduled_time (unique combination)
            if not (
                p.get("path") == target_post.get("path") and
                p.get("scheduled_time") == target_post.get("scheduled_time")
            ):
                new_posts.append(p)

        with open(SCHEDULED_POSTS_FILE, "w", encoding="utf-8") as f:
            json.dump({"posts": new_posts}, f, indent=4)

    # ---------------------------------------------------------
    # STEP 3: Batch Analysis Engine
    # ---------------------------------------------------------
    def analyze_all_batches(self):
        """
        Reads scheduled_posts.json and returns:
            - a list of continuous batches (date ranges)
            - a list of open gaps between those batches

        Example return:
            batches = [
                { "start": date(2026,1,1), "end": date(2026,1,31), "batch_id": "ABC" },
                { "start": date(2026,2,2), "end": date(2026,2,18), "batch_id": "DEF" }
            ]

            gaps = [
                { "from": date(2026,2,1), "to": date(2026,2,1) }
            ]
        """

        # Load JSON data
        try:
            with open(SCHEDULED_POSTS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                posts = data.get("posts", [])
        except:
            return [], []  # no data

        if not posts:
            return [], []

        # Extract date + batch_id pairs
        parsed = []
        for p in posts:
            try:
                dt = datetime.strptime(p["scheduled_time"], "%Y-%m-%d %H:%M:%S").date()
                batch_id = p.get("batch_id", None)
                parsed.append((dt, batch_id))
            except:
                pass

        if not parsed:
            return [], []

        # Sort by date
        parsed.sort(key=lambda x: x[0])

        # -----------------------------------------------------
        # Group posts by batch_id into continuous date ranges
        # -----------------------------------------------------
        ranges = {}
        for dt, bid in parsed:
            if bid not in ranges:
                ranges[bid] = []
            ranges[bid].append(dt)

        continuous = []
        for bid, date_list in ranges.items():
            date_list.sort()
            continuous.append({
                "batch_id": bid,
                "start": date_list[0],
                "end": date_list[-1],
                "count": len(date_list)
            })

        # Sort ranges chronologically
        continuous.sort(key=lambda x: x["start"])

        # -----------------------------------------------------
        # Detect gaps between continuous ranges
        # -----------------------------------------------------
        gaps = []
        for i in range(len(continuous) - 1):
            end_prev = continuous[i]["end"]
            start_next = continuous[i+1]["start"]

            if (start_next - end_prev).days > 1:
                gaps.append({
                    "from": end_prev + timedelta(days=1),
                    "to": start_next - timedelta(days=1)
                })

        return continuous, gaps

    # ---------------------------------------------------------
    # STEP 4: Popup Skeleton — Shows batch info (no buttons yet)
    # ---------------------------------------------------------
    def show_existing_batch_popup(self, batches, gaps):
        """
        This popup only DISPLAYS information.
        Buttons and actions will be added in STEP 5.
        """

        popup = tk.Toplevel(self.root)
        popup.title("Scheduled Posts Detected")
        popup.configure(bg="#f5f5f5")
        popup.geometry("480x460")
        popup.resizable(False, False)

        # Make modal
        popup.transient(self.root)
        popup.grab_set()

        # Title
        tk.Label(
            popup,
            text="Scheduled Posts Already Exist",
            font=("Segoe UI", 14, "bold"),
            fg="#2c3e50",
            bg="#f5f5f5"
        ).pack(pady=(20, 10))

        # ------------------------
        # BATCH LIST DISPLAY
        # ------------------------
        batch_frame = tk.Frame(popup, bg="#f5f5f5")
        batch_frame.pack(fill="x", padx=20, pady=(0, 10))

        tk.Label(
            batch_frame,
            text="Existing continuous batches:",
            font=("Segoe UI", 11, "bold"),
            fg="#000000",
            bg="#f5f5f5"
        ).pack(anchor="w")

        if not batches:
            tk.Label(
                batch_frame,
                text="(None)",
                font=("Segoe UI", 11),
                bg="#f5f5f5"
            ).pack(anchor="w", pady=5)
        else:
            for b in batches:
                msg = f"• {b['start'].strftime('%b %d, %Y')}  →  {b['end'].strftime('%b %d, %Y')}"
                tk.Label(
                    batch_frame,
                    text=msg,
                    font=("Segoe UI", 11),
                    bg="#f5f5f5"
                ).pack(anchor="w", pady=2)

        # ------------------------
        # GAP LIST DISPLAY
        # ------------------------
        gap_frame = tk.Frame(popup, bg="#f5f5f5")
        gap_frame.pack(fill="x", padx=20, pady=(0, 10))

        tk.Label(
            gap_frame,
            text="Open dates:",
            font=("Segoe UI", 11, "bold"),
            fg="#000000",
            bg="#f5f5f5"
        ).pack(anchor="w")

        if not gaps:
            tk.Label(
                gap_frame,
                text="(No open dates — posts are fully continuous)",
                font=("Segoe UI", 11),
                bg="#f5f5f5"
            ).pack(anchor="w", pady=5)
        else:
            for g in gaps:
                if g["from"] == g["to"]:
                    msg = f"• {g['from'].strftime('%b %d, %Y')}"
                else:
                    msg = f"• {g['from'].strftime('%b %d, %Y')}  →  {g['to'].strftime('%b %d, %Y')}"
                tk.Label(
                    gap_frame,
                    text=msg,
                    font=("Segoe UI", 11),
                    bg="#f5f5f5"
                ).pack(anchor="w", pady=2)

            # -----------------------------------------------------
            # BUTTON ROW (Safe placeholders for now)
            # -----------------------------------------------------
            btn_frame = tk.Frame(popup, bg="#f5f5f5")
            btn_frame.pack(fill="x", pady=20)

            # Modern dark-blue button style
            def make_btn(parent, text):
                return tk.Button(
                    parent,
                    text=text,
                    font=("Segoe UI", 10, "bold"),
                    bg="#2c3e50",
                    fg="white",
                    relief="flat",
                    cursor="hand2",
                    padx=14,
                    pady=6
                )

            # 1️⃣ Continue New Batch button
            continue_btn = make_btn(btn_frame, "Continue New Batch After Last Date →")
            continue_btn.grid(row=0, column=0, padx=8)

            # 2️⃣ Delete Existing Batches button
            delete_btn = make_btn(btn_frame, "Delete Existing Batches")
            delete_btn.grid(row=0, column=1, padx=8)

            # 3️⃣ Open Calendar button
            open_cal_btn = make_btn(btn_frame, "Open Calendar")
            open_cal_btn.grid(row=0, column=2, padx=8)

            # 4️⃣ Cancel button
            cancel_btn = make_btn(btn_frame, "Cancel")
            cancel_btn.grid(row=0, column=3, padx=8)

            # TEMPORARY: Buttons only close popup for now.
            cancel_btn.config(command=lambda: popup.destroy())
            continue_btn.config(command=lambda: popup.destroy())
            delete_btn.config(command=lambda: popup.destroy())
            open_cal_btn.config(command=lambda: popup.destroy())



    def replace_media_in_json(self, original_post, new_path):
        """Update the media path for an existing scheduled post."""
        try:
            with open(SCHEDULED_POSTS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
        except:
            return

        posts = data.get("posts", [])

        for p in posts:
            if (
                p.get("path") == original_post.get("path") and
                p.get("scheduled_time") == original_post.get("scheduled_time")
            ):
                p["original_path"] = new_path
                p["path"] = new_path  # Update media path
                p["teaser_style"] = "original"
                p["blur_strength"] = 40
                p["blur_mask"] = ""
                p["blur_tool"] = "entire"
                p["brush_data"] = []
                p["ellipse_objects"] = []
                p["blur_objects"] = []

        # Save back
        with open(SCHEDULED_POSTS_FILE, "w", encoding="utf-8") as f:
            json.dump({"posts": posts}, f, indent=4)


    # ---------------------------------------------------------
    # NEW 6A: Check if a batch already exists in scheduled_posts.json
    # ---------------------------------------------------------
    def batch_exists_in_json(self, batch_id):
        """Return True if the given batch_id exists anywhere in scheduled_posts.json."""
        try:
            with open(SCHEDULED_POSTS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
        except:
            return False

        posts = data.get("posts", [])
        return any(p.get("batch_id") == batch_id for p in posts)
    
    # ---------------------------------------------------------
    # 6B — Scan scheduled_posts.json and compute:
    #   • continuous date ranges
    #   • open (missing) dates between ranges
    #   • the final end date (for continuing a new batch)
    # ---------------------------------------------------------
    def analyze_existing_schedule(self):
        """
        Reads scheduled_posts.json and determines:
        - Continuous date ranges where posts exist
        - Open dates (gaps) between those date ranges
        - The last scheduled date (for 'continue new batch after')
        
        RETURNS:
            {
                "ranges": [(start_date, end_date), ...],
                "gaps":   [date, date, ...],
                "last_date": date or None
            }
        """

        try:
            with open(SCHEDULED_POSTS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
        except:
            return {"ranges": [], "gaps": [], "last_date": None}

        posts = data.get("posts", [])
        if not posts:
            return {"ranges": [], "gaps": [], "last_date": None}

        # --------------------------------------------
        # Extract all dates that contain posts
        # --------------------------------------------
        dates = set()
        for p in posts:
            try:
                dt = datetime.strptime(p["scheduled_time"], "%Y-%m-%d %H:%M:%S").date()
                dates.add(dt)
            except:
                continue

        if not dates:
            return {"ranges": [], "gaps": [], "last_date": None}

        sorted_dates = sorted(list(dates))

        # --------------------------------------------
        # Build continuous ranges
        # --------------------------------------------
        ranges = []
        start = sorted_dates[0]
        prev = sorted_dates[0]

        for d in sorted_dates[1:]:
            if (d - prev).days == 1:
                # still continuous
                prev = d
            else:
                # break in continuity → finalize previous range
                ranges.append((start, prev))
                start = d
                prev = d

        # append last range
        ranges.append((start, prev))

        # --------------------------------------------
        # Identify gaps between ranges
        # --------------------------------------------
        gaps = []
        for i in range(len(ranges) - 1):
            end_current = ranges[i][1]
            start_next = ranges[i + 1][0]
            # Any open dates between
            day = end_current + timedelta(days=1)
            while day < start_next:
                gaps.append(day)
                day += timedelta(days=1)

        # The last scheduled day
        last_date = ranges[-1][1]

        return {
            "ranges": ranges,
            "gaps": gaps,
            "last_date": last_date
        }

    # ---------------------------------------------------------
    # 6C — Build human-readable summary of schedule state
    # ---------------------------------------------------------
    def build_schedule_summary_message(self, analysis):
        """
        Takes output from analyze_existing_schedule() and produces
        a clean, readable message to show inside a popup dialog.

        Expected input 'analysis':
            {
                "ranges": [(date, date), ...],
                "gaps": [date, date, ...],
                "last_date": date
            }
        """

        ranges = analysis.get("ranges", [])
        gaps = analysis.get("gaps", [])
        last_date = analysis.get("last_date", None)

        # If no posts exist, return None → no popup needed
        if not ranges:
            return None

        lines = []
        lines.append("📌 Existing Scheduled Posts Found\n")

        # -----------------------------------------------------
        # Continuous ranges
        # -----------------------------------------------------
        lines.append("• Continuous ranges:")
        for r_start, r_end in ranges:
            lines.append(f"   - {r_start.strftime('%b %d')} → {r_end.strftime('%b %d')}")

        lines.append("")  # spacing

        # -----------------------------------------------------
        # Gaps (open dates)
        # -----------------------------------------------------
        if gaps:
            lines.append("• Open date(s):")
            for g in gaps:
                lines.append(f"   - {g.strftime('%b %d')}")
            lines.append("")
            lines.append("You may schedule those specific missing dates directly from the calendar view.")
            lines.append("")
        else:
            lines.append("• No open dates between scheduled ranges.\n")

        # -----------------------------------------------------
        # Continue new batch
        # -----------------------------------------------------
        if last_date:
            next_day = last_date + timedelta(days=1)
            lines.append(f"You may continue a new batch starting **{next_day.strftime('%b %d')}**.")

        lines.append("")
        lines.append("Or you may choose to delete one of the existing batches.")

        return "\n".join(lines)

    # ---------------------------------------------------------
    # 6D — Popup shown on launch when posts already exist
    # ---------------------------------------------------------
    def show_existing_schedule_popup(self, summary_text, analysis=None):
        """
        Displays a modal popup informing the user that scheduled posts already exist,
        shows the continuous ranges + gaps, and presents options for what to do next.
        """

        popup = tk.Toplevel(self.root)
        popup.title("Scheduled Posts Detected")
        popup.configure(bg="#ffffff")
        popup.geometry("520x480")
        popup.resizable(False, False)
        popup.transient(self.root)
        popup.grab_set()

        # -----------------------------
        # TITLE
        # -----------------------------
        tk.Label(
            popup,
            text="📌 Existing Scheduled Posts",
            font=("Segoe UI", 16, "bold"),
            bg="#ffffff",
            fg="#000000"
        ).pack(pady=(15, 10))

        # -----------------------------
        # SCROLLABLE TEXT AREA
        # -----------------------------
        text_frame = tk.Frame(popup, bg="#ffffff")
        text_frame.pack(fill="both", expand=True, padx=20, pady=(0, 10))

        canvas = tk.Canvas(text_frame, bg="#ffffff", highlightthickness=0)
        canvas.pack(side="left", fill="both", expand=True)

        scrollbar = tk.Scrollbar(text_frame, orient="vertical", command=canvas.yview)
        scrollbar.pack(side="right", fill="y")

        content = tk.Frame(canvas, bg="#ffffff")
        canvas.create_window((0, 0), window=content, anchor="nw")

        canvas.configure(yscrollcommand=scrollbar.set)

        def update_scroll_region(event=None):
            canvas.configure(scrollregion=canvas.bbox("all"))

        content.bind("<Configure>", update_scroll_region)

        # Summary text label
        tk.Label(
            content,
            text=summary_text,
            bg="#ffffff",
            fg="#333333",
            justify="left",
            font=("Segoe UI", 11),
            wraplength=460
        ).pack(anchor="w", pady=5)

        # -----------------------------
        # BUTTON BAR
        # -----------------------------
        btn_frame = tk.Frame(popup, bg="#ffffff")
        btn_frame.pack(pady=10)

        # Extract last scheduled date
        last_date = analysis.get("last_date")
        next_start_date = None
        if last_date:
            next_start_date = last_date + timedelta(days=1)

        # Continue new batch
        if next_start_date:
            def continue_batch():
                formatted = next_start_date.strftime("%m/%d/%Y")
                self.start_date.set(formatted)
                self.start_date_entry.delete(0, tk.END)
                self.start_date_entry.insert(0, formatted)
                popup.destroy()

            tk.Button(
                btn_frame,
                text=f"Continue New Batch (Start {next_start_date.strftime('%b %d')})",
                font=("Segoe UI", 10, "bold"),
                bg="#4a4a4a",
                fg="white",
                padx=10, pady=6,
                command=continue_batch
            ).pack(fill="x", pady=5)

        # Open Calendar (to edit open dates)
        tk.Button(
            btn_frame,
            text="Open Calendar to Edit Dates",
            font=("Segoe UI", 10, "bold"),
            bg="#f0f0f0",
            fg="#111111",
            padx=10, pady=6,
            relief="solid",
            bd=1,
            command=lambda: (popup.destroy(), self.open_calendar_view())
        ).pack(fill="x", pady=5)

        # Delete batch placeholder (next step will fully implement)
        tk.Button(
            btn_frame,
            text="Delete Existing Batch(es)",
            font=("Segoe UI", 10, "bold"),
            bg="#ff4d4d",
            fg="white",
            padx=10, pady=6,
            command=lambda: messagebox.showinfo(
                "Coming Soon",
                "Batch deletion will be enabled after the next step."
            )
        ).pack(fill="x", pady=5)

        # Cancel
        tk.Button(
            btn_frame,
            text="Cancel",
            font=("Segoe UI", 10),
            bg="#dddddd",
            fg="#000000",
            padx=10, pady=6,
            command=lambda: popup.destroy()
        ).pack(fill="x", pady=5)

    # -------------------------------------------------------
    # POPUP CALLBACKS
    # -------------------------------------------------------

    def should_close_popup(self, modal):
        """Return False so the popup stays open."""
        return False

    def delete_entire_batch(self, popup, analysis):
        """
        Deletes ALL posts belonging to each batch_id found in the analysis structure.
        """
        batch_ids = [b["batch_id"] for b in analysis.get("batches", [])]

        try:
            with open(SCHEDULED_POSTS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
        except:
            data = {"posts": []}

        posts = data.get("posts", [])

        # Remove posts matching any batch_id
        posts = [p for p in posts if p.get("batch_id") not in batch_ids]

        with open(SCHEDULED_POSTS_FILE, "w", encoding="utf-8") as f:
            json.dump({"posts": posts}, f, indent=4)

        popup.destroy()
        messagebox.showinfo("Batch Deleted", "All scheduled posts for this batch were removed.")


    # ---------------------------------------------------------
    # STEP 2: Placeholder function for batch checking (logic added later)
    # ---------------------------------------------------------
    def check_existing_batches_on_launch(self):
        """Check scheduled_posts.json and show popup if posts already exist."""
        try:
            with open(SCHEDULED_POSTS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
        except:
            return

        posts = data.get("posts", [])
        if not posts:
            return

        # Extract and parse dates properly
        dates = []
        for p in posts:
            scheduled = p.get("scheduled_time")
            if scheduled:
                try:
                    dt = datetime.strptime(scheduled, "%Y-%m-%d %H:%M:%S")
                    dates.append(dt.date())
                except:
                    continue

        if not dates:
            return

        start_date = min(dates)
        end_date = max(dates)

        msg = (
            f"Scheduled posts already exist.\n\n"
            f"Start Date: {start_date.strftime('%b %d, %Y')}\n"
            f"End Date:   {end_date.strftime('%b %d, %Y')}\n\n"
            f"You may continue scheduling AFTER {end_date.strftime('%b %d')}.\n"
            f"Or you may delete all existing scheduled posts."
        )

        # DO NOT suppress this popup
        self.suppress_popup = False
        self.block_calendar_popups = False

        self.show_existing_schedule_popup(msg, None)


    # ---------------------------------------------------------
    # OPEN CLEAN EDITOR LIST FOR THAT DAY (NO POPUP HOVERING)
    # ---------------------------------------------------------
    def open_day_editor(self, year, month, day):
        """
        Clean, stable editor showing ALL scheduled posts for the selected day.
        Auto-sizes window for up to 3 posts; scrollbar only for 4+ posts.
        """

        # Destroy old hover popup if still present
        if hasattr(self, "active_day_popup") and self.active_day_popup:
            try:
                self.active_day_popup.destroy()
            except:
                pass
            self.active_day_popup = None

        # ------------------------------------------------------------
        # CREATE MAIN EDIT WINDOW
        # ------------------------------------------------------------
        win = tk.Toplevel(self.calendar_window)
        win.title(f"Edit Scheduled Posts – {month}/{day}/{year}")
        win.configure(bg="#1e1e1e")
        win.geometry("650x300")          # temporary, will auto-resize properly
        win.transient(self.calendar_window)
        win.grab_set()

        # ------------------------------------------------------------
        # LOAD POSTS FOR THIS DAY
        # ------------------------------------------------------------
        try:
            with open(SCHEDULED_POSTS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
        except:
            data = {"posts": []}

        posts_today = []
        for post in data.get("posts", []):
            try:
                ts = datetime.strptime(post["scheduled_time"], "%Y-%m-%d %H:%M:%S")
                if ts.year == year and ts.month == month and ts.day == day:
                    posts_today.append(post)
            except:
                continue

        # ------------------------------------------------------------
        # HEADER
        # ------------------------------------------------------------
        tk.Label(
            win,
            text=f"Scheduled Posts – {month}/{day}/{year}",
            font=("Segoe UI", 14, "bold"),
            bg="#1e1e1e",
            fg="white"
        ).pack(pady=10)

        # ------------------------------------------------------------
        # IF NO POSTS
        # ------------------------------------------------------------
        if not posts_today:
            tk.Label(
                win,
                text="No posts scheduled.",
                bg="#1e1e1e",
                fg="#bbbbbb",
                font=("Segoe UI", 12)
            ).pack(pady=20)
            return

        # ------------------------------------------------------------
        # SCROLL CONTAINER (scrollbar only used for 4+ posts)
        # ------------------------------------------------------------
        container = tk.Frame(win, bg="#1e1e1e")
        container.pack(fill="both", expand=True)

        canvas = tk.Canvas(container, bg="#1e1e1e", highlightthickness=0)
        canvas.pack(side="left", fill="both", expand=True)

        scrollbar = tk.Scrollbar(container, orient="vertical", command=canvas.yview)
        scrollbar.pack(side="right", fill="y")

        scroll_frame = tk.Frame(canvas, bg="#1e1e1e")
        canvas.create_window((0, 0), window=scroll_frame, anchor="nw")

        def _on_configure(event):
            canvas.configure(scrollregion=canvas.bbox("all"))

        scroll_frame.bind("<Configure>", _on_configure)
        canvas.configure(yscrollcommand=scrollbar.set)

        
        # ------------------------------------------------------------
        # RENDER EACH POST CARD (WITH COLLAPSIBLE EDIT SECTION)
        # ------------------------------------------------------------
        self.expanded_card = None  # track currently open card

        for item in posts_today:

            # ---------------------------
            # COLLAPSED CARD CONTAINER
            # ---------------------------
            card = tk.Frame(
                scroll_frame,
                bg="#ffffff",
                highlightbackground="#cccccc",
                highlightthickness=1,
                padx=10,
                pady=10
            )
            card.pack(fill="x", padx=10, pady=10)

            # ---------------------------
            # TOP (collapsed view)
            # ---------------------------
            top = tk.Frame(card, bg="#ffffff")
            top.pack(fill="x")

            # Thumbnail
            thumb = self.create_calendar_thumbnail(item["path"], size=120)
            lbl_img = tk.Label(top, image=thumb, bg="#ffffff")
            lbl_img.image = thumb
            lbl_img.pack(side="left", padx=5)

            # Caption + time
            right = tk.Frame(top, bg="#ffffff")
            right.pack(side="left", padx=15)

            # Caption
            tk.Label(
                right,
                text=item.get("caption", "(No caption)"),
                font=("Segoe UI", 11),
                bg="#ffffff",
                fg="#000000",
                wraplength=380,
                justify="left"
            ).pack(anchor="w")

            # Time
            try:
                ts = datetime.strptime(item["scheduled_time"], "%Y-%m-%d %H:%M:%S")
                time_str = ts.strftime("%I:%M %p")
            except:
                time_str = "Time Error"

            tk.Label(
                right,
                text=time_str,
                font=("Segoe UI", 10),
                bg="#ffffff",
                fg="#666666"
            ).pack(anchor="w", pady=(5, 0))

            # ---------------------------
            # CTA BADGE (VISUAL CONFIRMATION)
            # ---------------------------
            if item.get("cta"):
                cta = item["cta"]
                cta_type = cta.get("destination", "").upper()
                cta_text = cta.get("text", "").strip()

                # Build badge label
                badge_label = f"CTA · {cta_type}"
                if cta_text:
                    badge_label += f" · {cta_text}"

                tk.Label(
                    right,
                    text=badge_label,
                    font=("Segoe UI", 9, "bold"),
                    fg="#ffffff",
                    bg="#2b579a",
                    padx=6,
                    pady=1
                ).pack(anchor="w", pady=(4, 0))

            # Edit button
            edit_btn = tk.Button(
                top,
                text="Edit",
                font=("Segoe UI", 10, "bold"),
                bg="#f0f0f0",
                fg="#111111",
                relief="solid",
                bd=1,
                cursor="hand2"
            )
            edit_btn.pack(side="right", padx=10)


            # ---------------------------
            # EXPANDED SECTION (HIDDEN)
            # ---------------------------
            expanded = tk.Frame(card, bg="#ffffff")
            expanded.pack(fill="x", pady=(10, 5))
            expanded.pack_forget()

            # ------------------------------------------------------------
            # EDIT UI
            # ------------------------------------------------------------
            edit_original_path = item.get("original_path") or item.get("path")
            edit_teaser_style = (item.get("teaser_style") or "original").lower()
            try:
                edit_blur_strength = int(item.get("blur_strength", 40) or 40)
            except (TypeError, ValueError):
                edit_blur_strength = 40
            with Image.open(edit_original_path) as mask_source:
                edit_blur_mask = decode_mask(item.get("blur_mask"), mask_source.size)
            edit_blur_tool = item.get("blur_tool") or (
                "brush" if edit_teaser_style in {"paint_blur", "object_blur"} else "entire"
            )
            edit_blur_objects = item.get("blur_objects") or []
            if not edit_blur_objects and item.get("brush_data"):
                edit_blur_objects.extend({"type": "brush", "points": stroke} for stroke in item.get("brush_data", []))
            if not edit_blur_objects and item.get("ellipse_objects"):
                edit_blur_objects.extend(
                    {"type": "ellipse", "id": ellipse.get("id"), "bbox": ellipse.get("bbox")}
                    for ellipse in item.get("ellipse_objects", [])
                )

            edit_preview_panel = tk.Frame(expanded, bg="#ffffff")
            edit_preview_panel.pack(fill="x", pady=(5, 4))

            edit_images = tk.Frame(edit_preview_panel, bg="#ffffff")
            edit_images.pack(anchor="center")

            edit_original_panel = tk.Frame(edit_images, bg="#ffffff")
            edit_original_panel.pack(side="left", padx=(0, 12))
            edit_teaser_panel = tk.Frame(edit_images, bg="#ffffff")
            edit_teaser_panel.pack(side="left", padx=(12, 0))

            tk.Label(
                edit_original_panel,
                text="Original",
                font=("Segoe UI", 9, "bold"),
                bg="#ffffff",
                fg="#222222"
            ).pack()
            tk.Label(
                edit_teaser_panel,
                text="Preview",
                font=("Segoe UI", 9, "bold"),
                bg="#ffffff",
                fg="#222222"
            ).pack()

            edit_original_box = tk.Frame(edit_original_panel, bg="#ffffff", width=245, height=110)
            edit_original_box.pack()
            edit_original_box.pack_propagate(False)
            edit_teaser_box = tk.Frame(edit_teaser_panel, bg="#ffffff", width=245, height=110)
            edit_teaser_box.pack()
            edit_teaser_box.pack_propagate(False)

            edit_original_label = tk.Label(edit_original_box, bg="#ffffff")
            edit_original_label.place(relx=0.5, rely=0.5, anchor="center")
            edit_teaser_label = tk.Label(edit_teaser_box, bg="#ffffff")
            edit_teaser_label.place(relx=0.5, rely=0.5, anchor="center")

            edit_teaser_controls = tk.Frame(edit_preview_panel, bg="#ffffff")
            edit_teaser_controls.pack(anchor="center", pady=(3, 0))

            tk.Label(
                edit_teaser_controls,
                text="Blur Tool:",
                font=("Segoe UI", 9, "bold"),
                bg="#ffffff",
                fg="#222222"
            ).grid(row=0, column=0, padx=(0, 6), sticky="w")

            edit_teaser_style_var = tk.StringVar(
                value={
                    "paint_blur": "Brush",
                    "object_blur": "Ellipse" if edit_blur_tool == "ellipse" else "Brush",
                    "blur": "Blur",
                    "original": "Original",
                }.get(edit_teaser_style, "Original")
            )
            edit_teaser_style_menu = ttk.Combobox(
                edit_teaser_controls,
                textvariable=edit_teaser_style_var,
                values=["Original", "Blur", "Brush", "Ellipse"],
                state="readonly",
                width=10
            )
            edit_teaser_style_menu.grid(row=0, column=1, padx=(0, 14), sticky="w")

            tk.Label(
                edit_teaser_controls,
                text="Blur Strength:",
                font=("Segoe UI", 9, "bold"),
                bg="#ffffff",
                fg="#222222"
            ).grid(row=0, column=2, padx=(0, 6), sticky="w")

            edit_blur_strength_var = tk.IntVar(value=edit_blur_strength)
            edit_blur_slider = tk.Scale(
                edit_teaser_controls,
                from_=1,
                to=80,
                orient="horizontal",
                variable=edit_blur_strength_var,
                length=130,
                showvalue=True,
                bg="#ffffff",
                highlightthickness=0
            )
            edit_blur_slider.grid(row=0, column=3, sticky="w")
            edit_teaser_path_state = {"path": item.get("path")}

            def edit_fit_photo(file, max_size=(245, 110)):
                img = Image.open(file)
                img.thumbnail(max_size, Image.LANCZOS)
                return ImageTk.PhotoImage(img)

            def refresh_edit_teaser_preview(
                *_,
                original_path=edit_original_path,
                style_var=edit_teaser_style_var,
                strength_var=edit_blur_strength_var,
                slider=edit_blur_slider,
                preview_label=edit_teaser_label,
                state=edit_teaser_path_state
            ):
                style_label = style_var.get().lower()
                style = "object_blur" if style_label in {"brush", "ellipse"} else style_label
                slider.config(state="normal" if style in {"blur", "object_blur"} else "disabled")
                try:
                    rendered = render_teaser_image(
                        original_path,
                        style=style,
                        blur_strength=strength_var.get(),
                        blur_mask=edit_blur_mask,
                        blur_objects=edit_blur_objects
                    )
                    display = rendered.copy()
                    display.thumbnail((245, 110), Image.LANCZOS)
                    tk_img = ImageTk.PhotoImage(display)
                    preview_label.config(image=tk_img, text="")
                    preview_label.image = tk_img
                except Exception as e:
                    preview_label.config(image="", text="Preview Error", fg="red")
                    preview_label.image = None
                    print("Edit teaser preview error:", e)

            try:
                original_img = edit_fit_photo(edit_original_path)
                edit_original_label.config(image=original_img, text="")
                edit_original_label.image = original_img
                refresh_edit_teaser_preview()
            except Exception as e:
                edit_original_label.config(text="Preview Error", fg="red")
                print("Edit original preview error:", e)

            edit_teaser_style_var.trace_add("write", refresh_edit_teaser_preview)
            edit_blur_slider.config(command=lambda value: refresh_edit_teaser_preview())

            caption_frame = tk.Frame(expanded, bg="#ffffff")
            caption_frame.pack(fill="x", pady=(5, 4))

            tk.Label(
                caption_frame,
                text="Caption:",
                font=("Segoe UI", 10, "bold"),
                bg="#ffffff",
                fg="#000000"
            ).pack(anchor="w")

            caption_border = tk.Frame(
                caption_frame,
                bg="#ffffff",
                highlightthickness=1,
                highlightbackground="#d0d7de"
            )
            caption_border.pack(fill="x")

            caption_box = tk.Text(
                caption_border,
                height=4,
                wrap="word",
                font=("Segoe UI Emoji", 10),
                bd=0,
                padx=8,
                pady=2,
                bg="#ffffff",
                fg="#111111"
            )
            caption_box.pack(fill="both", expand=True)
            caption_box.insert("1.0", item.get("caption", ""))

            tk.Label(
                caption_frame,
                text="You can edit this caption manually. Just type your own caption here and click Save Changes to overwrite it.",
                font=("Segoe UI", 9, "italic"),
                fg="#6b6b6b",
                bg="#ffffff",
                wraplength=560,
                justify="left"
            ).pack(anchor="w", pady=(0, 2))

            # ---------------------------
            # DATE + TIME ROW
            # ---------------------------
            dt_row = tk.Frame(expanded, bg="#ffffff")
            dt_row.pack(fill="x", pady=(5, 10))

            # Date
            tk.Label(dt_row, text="Date:", bg="#ffffff").grid(
                row=0, column=0, sticky="w", padx=(0, 6)
            )
            date_entry = tk.Entry(dt_row, width=12)
            date_entry.grid(row=0, column=1, padx=(0, 24))

            # Time
            tk.Label(dt_row, text="Time:", bg="#ffffff").grid(
                row=0, column=2, sticky="w", padx=(0, 6)
            )
            time_entry = tk.Entry(dt_row, width=12)
            time_entry.grid(row=0, column=3, padx=(0, 24))

            # Post target
            tk.Label(dt_row, text="Post To:", bg="#ffffff").grid(
                row=1, column=0, sticky="w", padx=(0, 6), pady=(8, 0)
            )
            post_to_var = tk.StringVar(value=item.get("post_to", "main"))
            post_to_menu = ttk.Combobox(
                dt_row,
                textvariable=post_to_var,
                values=POST_TO_DESTINATIONS,
                state="readonly",
                width=10
            )
            post_to_menu.grid(row=1, column=1, sticky="w", pady=(8, 0))

            # GPT Caption Options
            gpt_options_var = tk.BooleanVar(value=False)
            gpt_checkbox = tk.Checkbutton(
                dt_row,
                text="GPT Caption Options",
                variable=gpt_options_var,
                bg="#ffffff",
                fg="#111111",
                font=("Segoe UI", 9),
                activebackground="#ffffff",
                highlightthickness=0,
                bd=0
            )
            gpt_checkbox.grid(row=0, column=4, padx=(0, 24), sticky="w")

            # Include CTA
            cta_enabled_var = tk.BooleanVar(value=False)
            cta_checkbox = tk.Checkbutton(
                dt_row,
                text="Include CTA",
                variable=cta_enabled_var,
                bg="#ffffff",
                fg="#111111",
                font=("Segoe UI", 9),
                activebackground="#ffffff",
                highlightthickness=0,
                bd=0
            )
            cta_checkbox.grid(row=0, column=5, sticky="w")


            # ---------------------------
            # CTA OPTIONS PANEL (HIDDEN)
            # ---------------------------
            cta_panel = tk.Frame(
                expanded,
                bg="#f7f7f7",
                highlightthickness=1,
                highlightbackground="#e0e0e0"
            )
            cta_panel.pack(fill="x", pady=(6, 8))
            cta_panel.pack_forget()


            # Destination + URL row
            cta_row_1 = tk.Frame(cta_panel, bg="#f7f7f7")
            cta_row_1.pack(fill="x", padx=10, pady=(8, 4))

            tk.Label(
                cta_row_1,
                text="Destination:",
                bg="#f7f7f7",
                font=("Segoe UI", 9)
            ).pack(side="left")

            cta_destination_var = tk.StringVar(value="dm")
            cta_destination = ttk.Combobox(
                cta_row_1,
                textvariable=cta_destination_var,
                values=CTA_DESTINATIONS,
                state="readonly",
                width=10
            )
            cta_destination.pack(side="left", padx=(6, 14))

            tk.Label(
                cta_row_1,
                text="URL:",
                bg="#f7f7f7",
                font=("Segoe UI", 9)
            ).pack(side="left")

            cta_url_var = tk.StringVar()
            cta_url_entry = tk.Entry(
                cta_row_1,
                textvariable=cta_url_var,
                width=40
            )
            cta_url_entry.pack(side="left", padx=(6, 0))


            # Button Text row
            cta_row_2 = tk.Frame(cta_panel, bg="#f7f7f7")
            cta_row_2.pack(fill="x", padx=10, pady=(0, 8))

            tk.Label(
                cta_row_2,
                text="Button Text:",
                bg="#f7f7f7",
                font=("Segoe UI", 9)
            ).pack(side="left")

            cta_button_text_var = tk.StringVar()
            cta_button_entry = tk.Entry(
                cta_row_2,
                textvariable=cta_button_text_var,
                width=30
            )
            cta_button_entry.pack(side="left", padx=(6, 0))


            # ---------------------------
            # AUTO-POPULATE CTA URL
            # ---------------------------
            def update_cta_url(*args):
                dest = cta_destination_var.get()
                if dest == "dm":
                    if cta_button_text_var.get().strip() in AUTO_CTA_BUTTON_TEXTS:
                        cta_button_text_var.set("")
                    cta_url_var.set(get_cta_destination_url("dm"))
                elif dest == "fanvue":
                    if cta_button_text_var.get().strip() in AUTO_CTA_BUTTON_TEXTS:
                        cta_button_text_var.set("")
                    cta_url_var.set(get_cta_destination_url("fanvue"))
                elif dest == "vault":
                    cta_url_var.set(get_cta_destination_url("vault"))
                    if not cta_button_text_var.get().strip() or cta_button_text_var.get().strip() in AUTO_CTA_BUTTON_TEXTS:
                        cta_button_text_var.set(CONTENT_VAULT_BUTTON_TEXT)
                elif dest == "main":
                    cta_url_var.set(get_cta_destination_url("main"))
                    if not cta_button_text_var.get().strip() or cta_button_text_var.get().strip() in AUTO_CTA_BUTTON_TEXTS:
                        cta_button_text_var.set(MAIN_CHANNEL_BUTTON_TEXT)
                else:
                    if cta_button_text_var.get().strip() in AUTO_CTA_BUTTON_TEXTS:
                        cta_button_text_var.set("")
                    cta_url_var.set("")

            cta_destination_var.trace_add("write", update_cta_url)
            update_cta_url()


            # ---------------------------
            # TOGGLE CTA PANEL
            # ---------------------------
            def make_cta_toggle(panel, var):
                def _toggle():
                    if var.get():
                        panel.pack(fill="x", pady=(6, 8))
                    else:
                        panel.pack_forget()
                return _toggle

            cta_checkbox.config(
                command=make_cta_toggle(cta_panel, cta_enabled_var)
            )

            # ---------------------------
            # PRE-FILL DATE & TIME
            # ---------------------------
            try:
                ts = datetime.strptime(item["scheduled_time"], "%Y-%m-%d %H:%M:%S")
                date_entry.insert(0, ts.strftime("%m/%d/%Y"))
                time_entry.insert(0, ts.strftime("%I:%M %p"))
            except:
                pass

            # ---------------------------
            # GPT OPTIONS PANEL
            # ---------------------------
            gpt_panel = tk.Frame(
                expanded,
                bg="#f7f7f7",
                highlightthickness=1,
                highlightbackground="#e0e0e0"
            )
            gpt_panel.pack(fill="x", pady=(6, 8))
            gpt_panel.pack_forget()

            tk.Label(
                gpt_panel,
                text="Click Regenerate for a new caption, or type notes below to guide the rewrite.",
                font=("Segoe UI", 9, "italic"),
                fg="#666666",
                bg="#f7f7f7"
            ).pack(anchor="w", padx=10, pady=(6, 4))

            gpt_prompt = tk.Text(
                gpt_panel,
                height=3,
                wrap="word",
                font=("Segoe UI", 9),
                bg="#ffffff",
                fg="#111111",
                padx=6,
                pady=4,
                relief="solid",
                bd=1,
                highlightthickness=1,
                highlightbackground="#d0d7de"
            )
            gpt_prompt.pack(fill="x", padx=10, pady=(0, 8))

            # ---------------------------
            # REGENERATE HANDLER (NO TONE)
            # ---------------------------
            def handle_regenerate(
                box=caption_box,
                prompt=gpt_prompt
            ):
                image_desc = prompt.get("1.0", tk.END).strip()

                new_caption = self.regenerate_caption_with_gpt(
                    current_caption=box.get("1.0", tk.END).strip(),
                    image_description=image_desc
                )

                box.delete("1.0", tk.END)
                box.insert("1.0", new_caption)

            tk.Button(
                gpt_panel,
                text="Regenerate Caption",
                font=("Segoe UI", 9, "bold"),
                bg="#e6e6e6",
                fg="#111111",
                relief="solid",
                bd=1,
                padx=10,
                pady=4,
                cursor="hand2",
                command=handle_regenerate
            ).pack(anchor="e", padx=10, pady=(0, 8))



            # ---------------------------
            # GPT CHECKBOX TOGGLE HANDLER (PER-CARD SAFE)
            # ---------------------------
            def toggle_gpt_panel(panel=gpt_panel, var=gpt_options_var):
                if var.get():
                    panel.pack(fill="x", pady=(6, 12))
                else:
                    panel.pack_forget()

                # 🔑 Force modal + card to re-measure and resize
                win.after(10, finalize_size)

            gpt_options_var.trace_add(
                "write",
                lambda *_,
                    panel=gpt_panel,
                    var=gpt_options_var: toggle_gpt_panel(panel, var)
            )


            # ---------------------------
            # ACTION BUTTON ROW (LEFT + RIGHT)
            # ---------------------------
            btn_row = tk.Frame(expanded, bg="#ffffff")
            btn_row.pack(fill="x", pady=(15, 5))

            # ---------- LEFT SIDE ----------
            left_btns = tk.Frame(btn_row, bg="#ffffff")
            left_btns.pack(side="left")

            def replace_media_handler(p=item):
                filetypes = [
                    ("Image Files", "*.png *.jpg *.jpeg *.webp"),
                    ("Video Files", "*.mp4 *.mov *.avi"),
                    ("All Files", "*.*")
                ]
                new_path = filedialog.askopenfilename(
                    title="Select New Media",
                    filetypes=filetypes
                )

                if not new_path:
                    return

                self.replace_media_in_json(p, new_path)

                ts = datetime.strptime(p["scheduled_time"], "%Y-%m-%d %H:%M:%S")
                win.destroy()
                self.open_day_editor(ts.year, ts.month, ts.day)

            def delete_post_handler(p=item):
                confirm = messagebox.askyesno(
                    "Delete Post",
                    "Are you sure you want to delete this scheduled post?"
                )
                if not confirm:
                    return

                self.delete_post_from_json(p)

                ts = datetime.strptime(p["scheduled_time"], "%Y-%m-%d %H:%M:%S")
                win.destroy()
                self.open_day_editor(ts.year, ts.month, ts.day)

            replace_btn = tk.Button(
                left_btns,
                text="Replace Media",
                font=("Segoe UI", 10, "bold"),
                bg="#f0f0f0",
                fg="#111111",
                padx=10,
                pady=4,
                relief="solid",
                bd=1,
                cursor="hand2",
                command=replace_media_handler
            )
            replace_btn.pack(side="left", padx=(0, 8))

            delete_btn = tk.Button(
                left_btns,
                text="Delete Post",
                font=("Segoe UI", 10, "bold"),
                bg="#d9534f",
                fg="white",
                padx=10,
                pady=4,
                relief="flat",
                cursor="hand2",
                command=delete_post_handler
            )
            delete_btn.pack(side="left")

            # ---------- RIGHT SIDE ----------
            right_btns = tk.Frame(btn_row, bg="#ffffff")
            right_btns.pack(side="right")

            
            def save_changes_handler(
                p=item,
                cap_box=caption_box,
                d_entry=date_entry,
                t_entry=time_entry,
                post_to=post_to_var,
                cta_enabled=cta_enabled_var,
                cta_dest=cta_destination_var,
                cta_url=cta_url_var,
                cta_text=cta_button_text_var,
                original_path=edit_original_path,
                teaser_style=edit_teaser_style_var,
                blur_strength=edit_blur_strength_var
            ):
                # ---------------------------
                # CAPTION
                # ---------------------------
                new_caption = cap_box.get("1.0", tk.END).strip()
                post_to_value = post_to.get()
                channel_id = get_post_channel_id(post_to_value)

                if post_to_value == "vault" and not channel_id:
                    messagebox.showerror("Error", "TELEGRAM_VAULT_CHANNEL_ID is not configured.")
                    return
                if post_to_value == "main" and not channel_id:
                    messagebox.showerror("Error", "TELEGRAM_CHANNEL_ID is not configured.")
                    return

                # ---------------------------
                # DATE + TIME
                # ---------------------------
                raw_date = self.normalize_date_input(d_entry.get())
                raw_time = self.normalize_time_input(t_entry.get())

                try:
                    new_datetime = datetime.strptime(
                        f"{raw_date} {raw_time}",
                        "%m/%d/%Y %I:%M %p"
                    )
                except:
                    messagebox.showerror(
                        "Invalid Date/Time",
                        "Please enter a valid date (MM/DD/YYYY) and time (HH:MM AM/PM)."
                    )
                    return

                # ---------------------------
                # CTA PAYLOAD (THIS IS THE KEY FIX)
                # ---------------------------
                cta_payload = None
                if cta_enabled.get():
                    cta_url_value = get_cta_destination_url(cta_dest.get(), cta_url.get())

                    if cta_dest.get() == "vault" and not cta_url_value:
                        messagebox.showerror("Error", "TELEGRAM_CONTENT_VAULT_URL is not configured.")
                        return
                    if cta_dest.get() == "main" and not cta_url_value:
                        messagebox.showerror("Error", "TELEGRAM_MAIN_CHANNEL_URL is not configured.")
                        return

                    if cta_url_value and not cta_url_value.startswith(("http://", "https://", "tg://")):
                        messagebox.showerror("Error", "CTA URL must start with http://, https://, or tg://.")
                        return

                    cta_payload = {
                        "destination": cta_dest.get(),
                        "url": cta_url_value,
                        "text": cta_text.get().strip()
                    }

                teaser_style_label = teaser_style.get().lower()
                teaser_style_value = "object_blur" if teaser_style_label in {"brush", "ellipse"} else teaser_style_label
                blur_tool_value = teaser_style_label if teaser_style_value == "object_blur" else "entire"
                blur_strength_value = int(blur_strength.get())
                try:
                    post_image_path = generate_teaser(
                        original_path,
                        style=teaser_style_value,
                        blur_strength=blur_strength_value,
                        blur_mask=edit_blur_mask,
                        blur_objects=edit_blur_objects
                    )
                except Exception as e:
                    messagebox.showerror("Error", f"Teaser generation failed:\n{e}")
                    return

                # ---------------------------
                # SAVE TO JSON
                # ---------------------------
                self.update_post_in_json(
                    original_post=p,
                    new_caption=new_caption,
                    new_datetime=new_datetime,
                    post_to=post_to_value,
                    channel_id=channel_id,
                    cta_data=cta_payload,
                    original_path=original_path,
                    post_path=post_image_path,
                    teaser_style=teaser_style_value,
                    blur_strength=blur_strength_value,
                    blur_mask=encode_mask(edit_blur_mask) if teaser_style_value == "object_blur" else "",
                    blur_tool=blur_tool_value,
                    brush_data=[
                        obj.get("points", []) for obj in edit_blur_objects
                        if obj.get("type") == "brush"
                    ] if teaser_style_value == "object_blur" else [],
                    ellipse_objects=[
                        obj for obj in edit_blur_objects
                        if obj.get("type") == "ellipse"
                    ] if teaser_style_value == "object_blur" else [],
                    blur_objects=edit_blur_objects if teaser_style_value == "object_blur" else []
                )

                # ---------------------------
                # REFRESH EDITOR
                # ---------------------------
                win.destroy()
                self.open_day_editor(
                    new_datetime.year,
                    new_datetime.month,
                    new_datetime.day
                )


            save_btn = tk.Button(
                right_btns,
                text="Save Changes",
                font=("Segoe UI", 10, "bold"),
                bg="#4a4a4a",
                fg="white",
                padx=12,
                pady=5,
                relief="flat",
                cursor="hand2",
                command=save_changes_handler
            )
            save_btn.pack(side="right")



            # ---------------------------
            # EXPAND / COLLAPSE HANDLER
            # ---------------------------
            def toggle_expand(e=None, c=card, exp=expanded):
                # collapse previously expanded card
                if self.expanded_card and self.expanded_card != exp:
                    self.expanded_card.pack_forget()

                # toggle this one
                if exp.winfo_ismapped():
                    exp.pack_forget()
                    self.expanded_card = None
                else:
                    exp.pack(fill="x")
                    self.expanded_card = exp

                # resize day editor window
                win.update_idletasks()
                new_height = min(win.winfo_height() + exp.winfo_height() + 40, 900)
                win.geometry(f"700x{new_height}")

            edit_btn.config(command=toggle_expand)


        # ------------------------------------------------------------
        # AUTO-SIZE WINDOW BASED ON NUMBER OF POSTS
        # ------------------------------------------------------------
        def finalize_size():
            win.update_idletasks()

            content_height = scroll_frame.winfo_height()

            header_height = 110                # title + padding
            card_height = 260                  # visually tested
            max_no_scroll_height = header_height + card_height * 3

            total_height = header_height + content_height

            if total_height <= max_no_scroll_height:
                # ✔ Perfect auto-size for 1–3 posts
                scrollbar.pack_forget()
                win.geometry(f"650x{total_height}")
            else:
                # ✔ Enable scrolling for 4+
                scrollbar.pack(side="right", fill="y")
                win.geometry("650x850")

        # Run AFTER Tkinter lays everything out
        win.after(50, finalize_size)


    def _open_edit_from_calendar(self, day_posts):
        """Open the full edit window for all posts of a single day."""

        # -------------------------------------------------------
        # 1️⃣ Block ALL popup activity immediately
        # -------------------------------------------------------
        self.block_calendar_popups = True

        # Save original hover logic so we can restore later
        self._orig_hover_enter = getattr(self, "on_day_hover_enter", None)
        self._orig_hover_core = getattr(self, "handle_calendar_day_hover", None)

        # Disable ALL hover popups (prevents disappearing modal)
        self.on_day_hover_enter = lambda *a, **k: "break"
        self.handle_calendar_day_hover = lambda *a, **k: "break"

        # -------------------------------------------------------
        # 2️⃣ Create Edit Window
        # -------------------------------------------------------
        win = tk.Toplevel(self.calendar_window)
        self.edit_win = win

        win.title(f"Edit Scheduled Posts – {day_posts[0]['date_label']}")
        win.configure(bg="#f5f5f5")

        # Keep edit window on top briefly
        win.lift()
        win.attributes("-topmost", True)
        win.after(200, lambda: win.attributes("-topmost", False))

        # -------------------------------------------------------
        # ⭐ GLOBAL CAPTION HELPER (ITALIC)
        # -------------------------------------------------------
        helper_label = tk.Label(
            win,
            text="Click Regenerate for a new caption, or type notes below to guide the rewrite.",
            font=("Segoe UI", 9, "italic"),
            fg="#6b6b6b",
            bg="#f5f5f5",
            wraplength=700,
            justify="left"
        )
        helper_label.pack(anchor="w", padx=20, pady=(12, 6))

        # -------------------------------------------------------
        # 3️⃣ When edit window closes, restore normal behavior
        # -------------------------------------------------------
        def restore():
            self.block_calendar_popups = False

            # Restore hover behavior
            if self._orig_hover_enter:
                self.on_day_hover_enter = self._orig_hover_enter
            if self._orig_hover_core:
                self.handle_calendar_day_hover = self._orig_hover_core

            win.destroy()

        win.protocol("WM_DELETE_WINDOW", restore)
     
       
        
    def show_day_popup(self, event, year, month, day, cell_widget):
        """Floating popup for a specific calendar day with thumbnail + caption + time."""

        # ------------------------------------------------------------
        # BLOCK POPUPS WHILE EDIT WINDOW IS OPEN
        # ------------------------------------------------------------
        if getattr(self, "block_calendar_popups", False):
            return

        # ------------------------------------------------------------
        # DESTROY PREVIOUS POPUP
        # ------------------------------------------------------------
        if self.active_day_popup:
            try:
                if hasattr(self.active_day_popup, "after_id"):
                    self.active_day_popup.after_cancel(self.active_day_popup.after_id)
            except:
                pass
            try:
                self.active_day_popup.destroy()
            except:
                pass

        # ------------------------------------------------------------
        # CREATE POPUP WINDOW
        # ------------------------------------------------------------
        popup = tk.Toplevel(self.calendar_window)
        popup.overrideredirect(True)
        popup.configure(bg="#1e1e1e")

        popup.attributes("-topmost", True)
        popup.after(80, lambda: popup.attributes("-topmost", False))

        self.active_day_popup = popup

        # ------------------------------------------------------------
        # STICKY POPUP HOVER FIX
        # ------------------------------------------------------------
        # When mouse enters popup → keep it open
        popup.bind("<Enter>", lambda e: self._popup_enter())

        # When mouse leaves popup → check if day tile also left
        popup.bind("<Leave>", lambda e: self._popup_leave())

        # ------------------------------------------------------------
        # HEADER
        # ------------------------------------------------------------
        header = tk.Label(
            popup,
            text=f"Scheduled Posts – {month}/{day}/{year}",
            font=("Segoe UI", 12, "bold"),
            bg="#1e1e1e",
            fg="white"
        )
        header.pack(pady=(8, 5))

        # ------------------------------------------------------------
        # LOAD POSTS FOR THIS DAY
        # ------------------------------------------------------------
        try:
            with open(SCHEDULED_POSTS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
        except:
            data = {"posts": []}

        posts_today = []
        for post in data.get("posts", []):
            try:
                ts = datetime.strptime(post["scheduled_time"], "%Y-%m-%d %H:%M:%S")
                if ts.year == year and ts.month == month and ts.day == day:
                    posts_today.append(post)
            except:
                continue

        # ------------------------------------------------------------
        # IF NO POSTS
        # ------------------------------------------------------------
        if not posts_today:
            tk.Label(
                popup,
                text="No posts scheduled.",
                bg="#1e1e1e",
                fg="#bbbbbb"
            ).pack(pady=10)
            return

        # ------------------------------------------------------------
        # RENDER EACH POST
        # ------------------------------------------------------------
        for item in posts_today:

            frame = tk.Frame(popup, bg="#1e1e1e")
            frame.pack(padx=12, pady=10, anchor="w")
            frame.configure(width=420, height=180)
            frame.pack_propagate(False)

            
            # ------------------------------------------------------------
            # EDIT CLICK HANDLER — FINAL FIX
            # ------------------------------------------------------------
            def handle_edit_click(event, item=item):

                # Stop ALL popups immediately
                self.block_calendar_popups = True

                # Freeze calendar hover handlers
                self._orig_hover_enter = getattr(self, "on_day_hover_enter", None)
                self._orig_hover_core = getattr(self, "handle_calendar_day_hover", None)

                self.on_day_hover_enter = lambda *a, **k: "break"
                self.handle_calendar_day_hover = lambda *a, **k: "break"

                # Destroy popup safely
                try:
                    if self.active_day_popup:
                        if hasattr(self.active_day_popup, "after_id"):
                            self.active_day_popup.after_cancel(self.active_day_popup.after_id)
                        self.active_day_popup.destroy()
                except:
                    pass

                self.active_day_popup = None

                # Attach modal to the calendar
                self.edit_parent = self.calendar_window

                # Open modal
                self._open_edit_from_calendar(item)

                # Keep modal on top
                try:
                    self.edit_win.lift()
                    self.edit_win.attributes("-topmost", True)
                    self.edit_win.after(300, lambda: self.edit_win.attributes("-topmost", False))
                except:
                    pass

                # Restore logic on close
                def restore():
                    self.block_calendar_popups = False

                    if self._orig_hover_enter:
                        self.on_day_hover_enter = self._orig_hover_enter
                    if self._orig_hover_core:
                        self.handle_calendar_day_hover = self._orig_hover_core

                    self.edit_win.destroy()

                if hasattr(self, "edit_win") and self.edit_win:
                    self.edit_win.protocol("WM_DELETE_WINDOW", restore)

                return "break"
          

            # ------------------------------------------------------------
            # THUMBNAIL
            # ------------------------------------------------------------
            img_path = item.get("path")
            thumb = None
            if img_path and os.path.exists(img_path):
                try:
                    im = Image.open(img_path)
                    im.thumbnail((180, 180))
                    thumb = ImageTk.PhotoImage(im)
                except:
                    thumb = None

            if thumb:
                lbl = tk.Label(frame, image=thumb, bg="#1e1e1e")
                lbl.image = thumb
                lbl.pack(side="left", padx=5)
            else:
                tk.Label(frame, text="[image missing]", fg="white", bg="#1e1e1e")\
                    .pack(side="left", padx=5)

            # ------------------------------------------------------------
            # RIGHT SIDE DETAILS
            # ------------------------------------------------------------
            right = tk.Frame(frame, bg="#1e1e1e")
            right.pack(side="left", padx=10)

            caption = item.get("caption", "").strip() or "(No caption)"

            tk.Label(
                right,
                text=caption,
                bg="#1e1e1e",
                fg="white",
                wraplength=240,
                justify="left",
                font=("Segoe UI", 10)
            ).pack(anchor="w")

            try:
                ts = datetime.strptime(item["scheduled_time"], "%Y-%m-%d %H:%M:%S")
                time_str = ts.strftime("%I:%M %p")
            except:
                time_str = item["scheduled_time"]

            tk.Label(
                right,
                text=time_str,
                bg="#1e1e1e",
                fg="#cccccc",
                font=("Segoe UI", 9)
            ).pack(anchor="w", pady=(4, 0))

        # ------------------------------------------------------------
        # POSITION POPUP
        # ------------------------------------------------------------
        popup.update_idletasks()

        popup_w = popup.winfo_width()
        popup_h = popup.winfo_height()

        cx = cell_widget.winfo_rootx()
        cy = cell_widget.winfo_rooty()
        cw = cell_widget.winfo_width()

        x = cx + cw - 6
        y = cy + 2

        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()

        if x + popup_w > screen_w:
            x = cx - popup_w + 6
        if y + popup_h > screen_h:
            y = cy - popup_h + 6

        popup.geometry(f"+{x}+{y}")

        # ------------------------------------------------------------
        # REMOVED AUTO-CLOSE — POPUP IS NOW STICKY
        # ------------------------------------------------------------
        popup.after_id = None


    def _popup_enter(self):
        self.hovering_popup = True   
    
    def _popup_leave(self):
        self.hovering_popup = False
        # Close only if not hovering day tile
        if not self.hovering_day:
            if self.active_day_popup:
                try:
                    self.active_day_popup.destroy()
                except:
                    pass
                self.active_day_popup = None
    

    def _popup_autoclose_check(self, popup):
        """Automatically close popup when neither the cell nor popup is hovered."""
        if not popup.winfo_exists():
            return

        if not self.popup_hovering:
            try:
                popup.destroy()
            except:
                pass
            return

        popup.after(80, lambda: self._popup_autoclose_check(popup))


    def format_start_date(self, event=None):
        raw = self.start_date_entry.get().strip()

        # Ignore placeholder
        if raw == "MM/DD" or raw == "":
            return

        # ---- 1. Normalize formats ----
        # If user typed raw digits like 0102 → MMDD
        if raw.isdigit():
            if len(raw) == 3:  # MDD → M/DD
                raw = f"{raw[0]}/{raw[1:]}"
            elif len(raw) == 4:  # MMDD → MM/DD
                raw = f"{raw[:2]}/{raw[2:]}"
            elif len(raw) == 2:  # MD → M/D
                raw = f"{raw[0]}/{raw[1]}"
            else:
                return  # too short or too long for valid date

        # ---- 2. Parse mm/dd now that slash is guaranteed ----
        if "/" not in raw:
            return

        try:
            month, day = raw.split("/")
            month = int(month)
            day = int(day)
        except:
            return

        if not (1 <= month <= 12 and 1 <= day <= 31):
            return

        # ---- 3. Build date object with rollover ----
        from datetime import date
        today = date.today()
        year = today.year

        try:
            scheduled = date(year, month, day)
        except:
            return

        # If date already passed → next year
        if scheduled < today:
            scheduled = date(year + 1, month, day)

        formatted = scheduled.strftime("%m/%d/%Y")

        # ---- 4. Update the entry box ----
        self.start_date.set(formatted)
        self.start_date_entry.delete(0, tk.END)
        self.start_date_entry.insert(0, formatted)
        self.start_date_entry.config(foreground="black")

    
    def generate_random_times(self, posts_per_day):
        """
        Returns a list of datetime objects (local timezone)
        randomly selected inside EST time blocks.
        """

        # Convert string -> int
        try:
            posts = int(posts_per_day)
        except:
            posts = 1

        # Fallback protection
        if posts not in self.time_blocks_est:
            posts = 1

        blocks = self.time_blocks_est[posts]

        est = zoneinfo.ZoneInfo("America/New_York")
        local = zoneinfo.ZoneInfo("America/Chicago")  # CST/CDT automatically handled

        random_times = []

        for (start_h, start_m, end_h, end_m) in blocks:

            # Build EST start/end time boundaries
            start_t = time(start_h, start_m)
            end_t = time(end_h, end_m)

            # Compute today's date in EST
            today_est = datetime.now(est).date()

            # Build datetime objects
            start_dt = datetime.combine(today_est, start_t, tzinfo=est)
            end_dt   = datetime.combine(today_est, end_t, tzinfo=est)

            # Generate random second in range
            total_seconds = int((end_dt - start_dt).total_seconds())
            rand_offset = random.randint(0, total_seconds)

            random_est_dt = start_dt + timedelta(seconds=rand_offset)

            # Convert EST → local time
            random_local_dt = random_est_dt.astimezone(local)

            random_times.append(random_local_dt)

        return random_times
    

    def compute_schedule_for_day(self):
        """
        Generates the actual posting schedule for the selected Start Date
        using the EST time blocks + random offsets.
        """

        # ---- 1. Validate Start Date ----
        raw_date = self.start_date.get().strip()
        if raw_date == "" or raw_date == "MM/DD":
            messagebox.showwarning("Start Date Missing",
                                   "Please enter a valid Start Date before generating schedule.")
            return None

        try:
            start_dt = datetime.strptime(raw_date, "%m/%d/%Y").date()
        except:
            messagebox.showwarning("Invalid Date",
                                   "Start Date format must be MM/DD/YYYY.")
            return None

        # ---- 2. Posts per day ----
        try:
            posts = int(self.posts_per_day.get())
        except:
            posts = 1

        # ---- 3. Generate random EST → Local posting times ----
        random_times_local = self.generate_random_times(posts)

        # ---- 4. Replace the date portion with the chosen Start Date ----
        schedule = []
        for rt in random_times_local:
            fixed_dt = rt.replace(year=start_dt.year,
                                  month=start_dt.month,
                                  day=start_dt.day)
            schedule.append(fixed_dt)

        # Sort chronologically
        schedule.sort()

        # ---- 5. Store in UI object for later use ----
        self.daily_schedule = schedule

        return schedule


    def generate_full_schedule(self):
        """
        Assign posting times to ALL media items, spanning multiple days.
        Each day uses the Posts/Day time blocks with random offsets.
        """

        # Validate start date
        raw_date = self.start_date.get().strip()
        if raw_date == "" or raw_date == "MM/DD":
            messagebox.showwarning("Start Date Missing",
                                "Please enter a Start Date before uploading media.")
            return

        try:
            current_date = datetime.strptime(raw_date, "%m/%d/%Y").date()
        except:
            messagebox.showwarning("Invalid Date",
                                "Start Date format must be MM/DD/YYYY.")
            return

        # Posts per day
        try:
            posts = int(self.posts_per_day.get())
        except:
            posts = 1

        idx = 0   # index of media_files

        while idx < len(self.media_files):

            # Get random times for this day (local timezone already)
            day_times = self.generate_random_times(posts)
            day_times.sort()

            # For each post per day, assign time if we still have media left
            for t in day_times:
                if idx >= len(self.media_files):
                    break

                # Replace date portion with actual scheduled day
                ts = t.replace(
                    year=current_date.year,
                    month=current_date.month,
                    day=current_date.day
                )

                self.media_files[idx]["scheduled_time"] = ts
                idx += 1

            # Move to next day
            current_date += timedelta(days=1)


    # ---------------------------------------------------------
    # Force hide preview (when leaving the whole app)
    # ---------------------------------------------------------
    def force_hide_preview(self, event=None):
        if self.preview_win:
            self.preview_win.withdraw()
    
    def check_existing_batches_on_launch(self):
        """Show a modal popup if scheduled_posts.json already contains posts."""

        try:
            with open(SCHEDULED_POSTS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
        except:
            return  # No file = nothing to show

        posts = data.get("posts", [])
        if not posts:
            return  # No posts = no popup

        # ----------------------------
        # Extract valid scheduled dates
        # ----------------------------
        dates = []
        for p in posts:
            ts = p.get("scheduled_time", "")
            try:
                dt = datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
                dates.append(dt.date())
            except:
                continue

        if not dates:
            return

        start_date = min(dates)
        end_date = max(dates)

        # ----------------------------
        # CREATE CENTERED MODAL POPUP
        # ----------------------------
        popup = tk.Toplevel(self.root)
        popup.title("Existing Scheduled Posts")
        popup.configure(bg="#ffffff")
        popup.transient(self.root)
        popup.grab_set()  # <-- BLOCKS UI until dismissed

        # Size & position
        w, h = 420, 220
        popup.update_idletasks()
        sw = popup.winfo_screenwidth()
        sh = popup.winfo_screenheight()
        x = int((sw - w) / 2)
        y = int((sh - h) / 2)
        popup.geometry(f"{w}x{h}+{x}+{y}")

        # Label text
        msg = (
            f"You already have scheduled posts.\n\n"
            f"Date Range:\n"
            f"{start_date.strftime('%b %d, %Y')} → {end_date.strftime('%b %d, %Y')}\n\n"
            "Do you want to continue scheduling?"
        )

        label = tk.Label(
            popup,
            text=msg,
            bg="#ffffff",
            fg="#333333",
            font=("Segoe UI", 11),
            justify="center"
        )
        label.pack(pady=20)

        # Close button
        btn = tk.Button(
            popup,
            text="OK",
            command=popup.destroy,
            width=12,
            bg="#e0e0e0",
            relief="flat",
            font=("Segoe UI", 10)
        )
        btn.pack(pady=10)


    # ---------------------------------------------------------
    # Main preview hide function
    # ---------------------------------------------------------
    def hide_preview(self, event=None):
        if self.preview_win:
            self.preview_win.withdraw()
    
    # ---------------------------------------------------------
    # Modern top-bar button (matches Story Scheduler look)
    # ---------------------------------------------------------
    def make_top_button(self, parent, text, command=None):
        btn = ttk.Button(
            parent,
            text=text,
            style="Topbar.TButton",
            command=command,
            cursor="hand2"
        )
        return btn

    # ---------------------------------------------------------
    # Build UI
    # ---------------------------------------------------------
    def build_ui(self):

        # ---------------------------------------------------------
        # Modern styles using ttkbootstrap Style()
        # ---------------------------------------------------------
        style = tb.Style()   # FIXED — must use ttkbootstrap Style

        # Topbar button style
        style.configure(
            "Topbar.TButton",
            font=("Segoe UI", 10),
            padding=6
        )

        # Modern persona dropdown (Flatly theme)
        style.configure(
            "Modern.TCombobox",
            font=("Segoe UI", 11),
            padding=8,
            foreground="#2c3e50",
            fieldbackground="white",
            background="white",
            bordercolor="#bdc3c7",
            borderwidth=1,
            relief="flat"
        )

        style.map(
            "Modern.TCombobox",
            fieldbackground=[
                ("readonly", "white"),
                ("hover", "#e8f0fe"),
                ("focus", "white"),
            ],
            bordercolor=[
                ("focus", "#2980b9"),
                ("hover", "#3498db")
            ],
            foreground=[
                ("!disabled", "#2c3e50")
            ]
        )


        # ---------------------------------------------------------
        # TOP BAR
        # ---------------------------------------------------------
        # Modernized toolbar container
        top_frame = tk.Frame(
            self.root,
            bg="#f8f9fa",        # <<< Light Gray Modern Background
            height=70
        )
        top_frame.pack(fill="x")
        top_frame.pack_propagate(False)

        # Make toolbar columns evenly distributed
        for col in range(12):
            top_frame.grid_columnconfigure(col, weight=1)

        # Modern Persona Selector
        self.persona_combo = tb.Combobox(
            top_frame,
            textvariable=self.selected_persona,
            values=self.persona_names,
            state="readonly",
            width=18,
            style="Modern.TCombobox"
        )
        self.persona_combo.grid(row=0, column=1, padx=10)
        self.persona_combo.current(self.persona_names.index(self.selected_persona.get()))


        # ---------------------------------------------------------
        # Start Date (MM/DD placeholder)
        # ---------------------------------------------------------
        ttk.Label(
            top_frame,
            text="Start Date:",
            font=("Segoe UI", 11),
            background="#f8f9fa"   # ← NEW modern background
        ).grid(row=0, column=2, sticky="w")


        self.start_date_entry = ttk.Entry(top_frame, textvariable=self.start_date, width=12)
        self.start_date_entry.grid(row=0, column=3, padx=10)

        # Insert placeholder
        self.start_date_entry.insert(0, "MM/DD")
        self.start_date_entry.config(foreground="gray")

        # Remove placeholder when clicked
        def clear_placeholder(event):
            if self.start_date_entry.get() == "MM/DD":
                self.start_date_entry.delete(0, tk.END)
                self.start_date_entry.config(foreground="black")

        # Restore if blank
        def restore_placeholder(event):
            if self.start_date_entry.get().strip() == "":
                self.start_date_entry.insert(0, "MM/DD")
                self.start_date_entry.config(foreground="gray")

        self.start_date_entry.bind("<FocusIn>", clear_placeholder)
        self.start_date_entry.bind("<FocusOut>", restore_placeholder)
        self.start_date_entry.bind("<FocusOut>", self.format_start_date)

        # ---------------------------------------------------------
        # Modern Posts/Day Selector
        # ---------------------------------------------------------
        
        self.posts_combo = tb.Combobox(
            top_frame,
            textvariable=self.posts_per_day,
            values=["1", "2", "3"],
            state="readonly",
            width=5
        )
        self.posts_combo.grid(row=0, column=5, padx=10)


        # ---------------------------------------------------------
        # SEND TO CALENDAR BUTTON (Neutral Gray Style)
        # ---------------------------------------------------------
        send_btn = ttk.Label(
            top_frame,
            text="➤ Send to Calendar",
            font=("Segoe UI", 11),
            foreground="#444444",
            background="#f8f9fa",
            cursor="hand2"
        )
        send_btn.grid(row=0, column=6, padx=20)

        # Hover effects
        send_btn.bind("<Enter>", lambda e: send_btn.config(foreground="#000000"))
        send_btn.bind("<Leave>", lambda e: send_btn.config(foreground="#444444"))

        # Click event
        send_btn.bind("<Button-1>", lambda e: self.send_to_calendar())


        # ---------------------------------------------------------
        # CALENDAR VIEW BUTTON (Neutral Gray Style)
        # ---------------------------------------------------------
        calendar_btn = ttk.Label(
            top_frame,
            text="📅 Calendar",
            font=("Segoe UI", 11),
            foreground="#444444",
            background="#f8f9fa",
            cursor="hand2"
        )
        calendar_btn.grid(row=0, column=7, padx=20)
        calendar_btn.config(text="Scheduled Calendar")

        # Close scheduler → open calendar
        def open_calendar_and_close_scheduler(event=None):
            self.root.withdraw()
            self.open_calendar_view()

        calendar_btn.bind("<Button-1>", open_calendar_and_close_scheduler)

        # Hover effects
        calendar_btn.bind("<Enter>", lambda e: calendar_btn.config(foreground="#000000"))
        calendar_btn.bind("<Leave>", lambda e: calendar_btn.config(foreground="#444444"))


        # ---------------------------------------------------------
        # ADD POST BUTTON (opens existing Add New Post dialog)
        # ---------------------------------------------------------
        add_post_btn = ttk.Label(
            top_frame,
            text="+ Add Post",
            font=("Segoe UI", 11),
            foreground="#444444",
            background="#f8f9fa",
            cursor="hand2"
        )
        add_post_btn.grid(row=0, column=8, padx=20)
        add_post_btn.bind("<Button-1>", lambda e: self.open_add_post_modal())
        add_post_btn.bind("<Enter>", lambda e: add_post_btn.config(foreground="#000000"))
        add_post_btn.bind("<Leave>", lambda e: add_post_btn.config(foreground="#444444"))


        # ---------------------------------------------------------
        # CLOSE SCHEDULER BUTTON (Neutral Gray Style)
        # ---------------------------------------------------------
        close_btn = ttk.Label(
            top_frame,
            text="❌ Close Scheduler",
            font=("Segoe UI", 11),
            foreground="#444444",
            background="#f8f9fa",
            cursor="hand2"
        )
        close_btn.grid(row=0, column=9, padx=(20, 20), sticky="e")

        # Click behavior
        def close_scheduler(event=None):
            self.root.destroy()

        close_btn.bind("<Button-1>", close_scheduler)

        # Hover effects
        close_btn.bind("<Enter>", lambda e: close_btn.config(foreground="#000000"))
        close_btn.bind("<Leave>", lambda e: close_btn.config(foreground="#444444"))


        # ---------------------------------------------------------
        # MODERN DRAG & DROP UPLOAD BOX (Responsive Flatly Style)
        # ---------------------------------------------------------
        drag_frame = tk.Frame(
            self.root,
            bg="#ffffff",
            highlightbackground="#d0d7de",
            highlightthickness=2,
            height=140
        )
        drag_frame.pack(pady=(10, 15))
        drag_frame.pack_propagate(False)

        # Rounded-corner simulation highlight
        drag_frame.configure(highlightcolor="#c6cdd5")

        # Hover highlight effect
        def on_drag_enter(event=None):
            drag_frame.config(highlightbackground="#0d6efd", highlightcolor="#0d6efd")

        def on_drag_leave(event=None):
            drag_frame.config(highlightbackground="#d0d7de", highlightcolor="#c6cdd5")

        drag_frame.bind("<Enter>", on_drag_enter)
        drag_frame.bind("<Leave>", on_drag_leave)

        # Enable drag/drop
        drag_frame.drop_target_register(DND_FILES)
        drag_frame.dnd_bind("<<Drop>>", self.handle_drop)

        # Click to browse
        drag_frame.bind("<Button-1>", lambda e: self.pick_files_dialog())

        # Centered upload text
        drag_label = tk.Label(
            drag_frame,
            text="⬆️  Drop files here or click to browse",
            font=("Segoe UI", 11),
            bg="#ffffff",
            fg="#6c757d",
            justify="center"
        )
        drag_label.pack(expand=True)
        drag_label.bind("<Button-1>", lambda e: self.pick_files_dialog())

        # ---------------------------------------------------------
        # RESPONSIVE WIDTH (70% of window width)
        # ---------------------------------------------------------
        def resize_drag_frame(event=None):
            try:
                win_width = self.root.winfo_width()
                target_width = int(win_width * 0.835)   # 70% of window
                drag_frame.configure(width=target_width)
            except:
                pass

        self.root.bind("<Configure>", resize_drag_frame)
        self.root.after(50, resize_drag_frame)

        
        # ---------------------------------------------------------
        # CAPTION MENU (Dropdown used by Regenerate Caption button)
        # ---------------------------------------------------------
        self.caption_menu = tk.Menu(
            self.root,
            tearoff=0,
            bg="#2a2a2a",
            fg="white",
            activebackground="#444444",
            activeforeground="white"
        )

        # Generic GPT caption
        self.caption_menu.add_command(
            label="Regenerate Caption (Generic)",
            command=self.handle_write_caption
        )

        # Simple caption (describe image)
        self.caption_menu.add_command(
            label="Simple Caption (Describe Image)",
            command=self.handle_simple_caption
        )

        # Write your own caption
        self.caption_menu.add_command(
            label="Write My Own Caption",
            command=self.handle_write_caption
        )

        # Vision caption (Smart Vision)
        self.caption_menu.add_command(
            label="Send to Vision (Smart Caption)",
            command=self.handle_vision_caption
        )

        # ---------------------------------------------------------
        # MAIN TILE GRID WRAPPER FOR THE SCHEDULER (NOT calendar)
        # ---------------------------------------------------------
        grid_frame = tk.Frame(self.root, bg="#ffffff")
        grid_frame.pack(fill="both", expand=True, padx=20, pady=(5, 20))

        self.grid_frame = grid_frame

        # ---------------------------------------------------------
        # TILE GRID (CENTERED) — Modernized Tiles (No Blue Hover)
        # ---------------------------------------------------------
        self.tile_frames = []

        # Modern neutral palette
        TILE_BG = "#ffffff"
        TILE_BORDER = "#d0d7de"
        TILE_HOVER_BORDER = "#cbd3da"   # soft gray hover
        TILE_HOVER_BG = "#ffffff"

        # Create EXACTLY 15 tiles (3 rows × 5 columns)
        for row in range(3):
            for col in range(5):

                # --- Outer tile wrapper ---
                wrapper = tk.Frame(
                    grid_frame,
                    width=182,
                    height=182,
                    bg="#ffffff",
                    highlightthickness=0,
                    bd=0
                )
                wrapper.grid(row=row, column=col, padx=12, pady=12)
                wrapper.grid_propagate(False)

                # --- Inner tile ---
                tile = tk.Frame(
                    wrapper,
                    width=180,
                    height=180,
                    bg=TILE_BG,
                    highlightthickness=1,
                    highlightbackground=TILE_BORDER,
                    bd=0
                )
                tile.place(relx=0.5, rely=0.5, anchor="center")
                tile.grid_propagate(False)

                # -------------------------
                # Hover = VERY subtle neutral effect
                # -------------------------
                def on_enter(e, t=tile):
                    t.config(
                        highlightbackground=TILE_HOVER_BORDER,
                        highlightthickness=1,
                        bg=TILE_HOVER_BG
                    )

                def on_leave(e, t=tile):
                    t.config(
                        highlightbackground=TILE_BORDER,
                        highlightthickness=1,
                        bg=TILE_BG
                    )

                # Bind hover to BOTH wrapper + tile
                wrapper.bind("<Enter>", on_enter)
                wrapper.bind("<Leave>", on_leave)
                tile.bind("<Enter>", on_enter)
                tile.bind("<Leave>", on_leave)

                # Save reference
                self.tile_frames.append(tile)

        # ---------------------------------------------------------
        # END OF TILE GRID — pagination MUST go AFTER this line
        # ---------------------------------------------------------


        # ---------------------------------------------------------
        # PAGINATION — Modern Flatly-Style Navigation
        # ---------------------------------------------------------
        pagination = ttk.Frame(self.root, padding=(10, 15))
        pagination.pack(fill="x")

        nav = ttk.Frame(pagination)
        nav.pack(anchor="center")

        # FIRST PAGE
        self.first_btn = ttk.Button(
            nav,
            text="⏮ First",
            command=self.goto_first_page,
            style="Topbar.TButton"
        )
        self.first_btn.pack(side="left", padx=12)

        # PREVIOUS PAGE
        self.prev_btn = ttk.Button(
            nav,
            text="<< Prev",
            command=self.prev_page,
            style="Topbar.TButton"
        )
        self.prev_btn.pack(side="left", padx=12)

        # PAGE LABEL (center text)
        self.page_label = ttk.Label(
            nav,
            text="Page 1 of 1 (0 items)",
            font=("Segoe UI", 11)
        )
        self.page_label.pack(side="left", padx=18)

        # NEXT PAGE
        self.next_btn = ttk.Button(
            nav,
            text="Next >>",
            command=self.next_page,
            style="Topbar.TButton"
        )
        self.next_btn.pack(side="left", padx=12)

        # LAST PAGE
        self.last_btn = ttk.Button(
            nav,
            text="Last ⏭",
            command=self.goto_last_page,
            style="Topbar.TButton"
        )
        self.last_btn.pack(side="left", padx=12)


        
    # ---------------------------------------------------------
    # Drag/Drop
    # ---------------------------------------------------------
    def handle_drop(self, event):
        raw = self.start_date.get().strip()

        # Block if date is missing or placeholder
        if raw == "" or raw == "MM/DD":
            messagebox.showwarning(
                "Start Date Required",
                "Please enter a valid Start Date before uploading media."
            )
            return

        try:
            datetime.strptime(raw, "%m/%d/%Y")
        except:
            messagebox.showwarning(
                "Invalid Date Format",
                "Please enter a valid date in MM/DD or MM/DD/YYYY format before uploading."
            )
            return

        files = self.root.splitlist(event.data)
        self.handle_new_files(files)


    # ---------------------------------------------------------
    # File Picker
    # ---------------------------------------------------------
    def pick_files_dialog(self):
        """
        Open file picker ONLY if a valid formatted date exists.
        Prevents uploading if date is missing or still set to 'MM/DD'.
        """
        if getattr(self, "drag_disabled", False):
            return

        raw = self.start_date.get().strip()

        # Block invalid or placeholder date
        if raw == "" or raw == "MM/DD":
            messagebox.showwarning(
                "Start Date Required",
                "Please enter a valid Start Date before uploading media."
            )
            return

        # Block if formatting has not yet converted MM/DD → MM/DD/YYYY
        try:
            datetime.strptime(raw, "%m/%d/%Y")
        except:
            messagebox.showwarning(
                "Invalid Date Format",
                "Please enter a valid date in MM/DD or MM/DD/YYYY format before uploading."
            )
            return

        # ---- If we reach here → date is valid, open picker ----
        paths = filedialog.askopenfilenames(
            title="Select Media",
            filetypes=[("Images & Videos", "*.jpg *.jpeg *.png *.webp *.mp4 *.mov")]
        )

        if not paths:
            return  # user canceled

        self.handle_new_files(list(paths))


    def handle_new_files(self, filepaths):
        """
        Handles dropped or selected media files.
        MUST NOT trigger scheduler logic when Add Post modal is open.
        """

        # ---------------------------------------------------------
        # 🚫 HARD BLOCK: If Add Post modal is open → return ONLY path
        # ---------------------------------------------------------
        if getattr(self, "modal_open", False):
            # The Add Post modal expects a single selected file
            return 

        # ---------------------------------------------------------
        # Normal Scheduler Workflow (ONLY when modal NOT open)
        # ---------------------------------------------------------
        img_exts = [".jpg", ".jpeg", ".png", ".webp"]
        vid_exts = [".mp4", ".mov"]

        for path in filepaths:
            ext = os.path.splitext(path)[1].lower()

            # ---------------------------------------------------------
            # IMAGES → Generate GPT Captions
            # ---------------------------------------------------------
            if ext in img_exts:
                thumb = self.create_image_thumbnail(path)
                self.media_files.append({
                    "original_path": path,
                    "path": path,
                    "teaser_style": "original",
                    "blur_strength": 40,
                    "thumb": thumb,
                    "is_video": False,
                    "post_to": "main",
                    "caption": "Generating…",  # placeholder shown in tile
                    "cta_enabled": False,
                    "cta_label": "",
                    "cta_destination_type": None,
                    "cta_destination_value": "",
                    "scheduled_time": None
                })

                # ⭐ Trigger GPT caption generation
                self.generate_caption_async(len(self.media_files) - 1)

            # ---------------------------------------------------------
            # VIDEOS → No GPT captions yet
            # ---------------------------------------------------------
            elif ext in vid_exts:
                thumb = self.create_video_thumbnail(path)
                self.media_files.append({
                    "original_path": path,
                    "path": path,
                    "teaser_style": "original",
                    "blur_strength": 40,
                    "thumb": thumb,
                    "is_video": True,
                    "post_to": "main",
                    "caption": "",   # videos not handled yet
                    "cta_enabled": False,
                    "cta_label": "",
                    "cta_destination_type": None,
                    "cta_destination_value": "",
                    "scheduled_time": None
                })

        # ---------------------------------------------------------
        # Generate posting schedule for all media
        # ---------------------------------------------------------
        print("\n📅 Generating full multi-day posting schedule...")
        self.generate_full_schedule()

        # Log schedule results
        for item in self.media_files:
            ts = item["scheduled_time"]
            if ts:
                print(" →", ts.strftime("%m/%d/%Y  %I:%M %p EST"))

        # ---------------------------------------------------------
        # Refresh UI tiles + pagination
        # ---------------------------------------------------------
        self.update_pagination_after_upload()


    # ---------------------------------------------------------
    # GPT CAPTION GENERATION (Async Worker)
    # ---------------------------------------------------------
    def generate_caption_async(self, index):
        """
        Spawns a background thread to generate a caption for media_files[index].
        """
        import threading
        t = threading.Thread(target=self._caption_worker, args=(index,), daemon=True)
        t.start()
        

    def _caption_worker(self, index):
        """
        Background thread:
        - Selects a unique opener
        - Calls GPT to complete the caption
        - Applies all style rules for flirty Telegram captions
        - Pushes the result back to the main UI thread
        """
        try:
            item = self.media_files[index]

            # Persona name influences tone only
            try:
                persona = self.selected_persona.get()
            except Exception:
                persona = "Ava"

            # 🔥 Step 3: pick a unique opener for THIS caption
            opener = self.pick_unique_opener()

            # 🔥 Build GPT prompt — opener must be used exactly as-is
            prompt_text = (
                f"Start the caption with EXACTLY this opener: '{opener}'\n"
                "Continue naturally from it.\n\n"
                "Rules:\n"
                "- Total caption must be 1–2 sentences ONLY.\n"
                "- Do NOT reference the image, pose, outfit, or setting.\n"
                "- Tone should be teasing, playful, confident, feminine, seductive-but-safe.\n"
                "- Include at least one emoji placed naturally in the text.\n"
                "- No hashtags and no greetings.\n"
                "- Produce ONE caption only.\n"
                "- Avoid repetitive structure from previous captions.\n"
            )

            # 🔥 GPT call
            response = client.responses.create(
                model="gpt-4.1-mini",
                instructions=(
                    f"You are {persona}, a seductive but tasteful female creator writing "
                    "flirty Telegram captions for a mostly male audience.\n"
                    "Your style: confident, playful, teasing, warm — never explicit."
                ),
                input=prompt_text
            )

            raw_caption = (response.output_text or "").strip()
            if not raw_caption:
                raise ValueError("GPT returned empty caption")

        except Exception as e:
            print("Caption error:", e)
            raw_caption = "Feeling a little bold tonight… should I tease you more? 😏✨"

        # 🔥 Push result safely to UI thread
        self.root.after(0, lambda: self.set_caption(index, raw_caption))


    def set_caption(self, index, caption):
        """
        Safely updates caption stored in media_files AND refreshes the tile UI.
        """
        try:
            self.media_files[index]["caption"] = caption
        except Exception as e:
            print("Error storing caption:", e)
            return

        # Refresh tile UI so the new caption appears visually
        try:
            self.refresh_tiles()
        except Exception as e:
            print("Tile refresh error:", e)


    # ---------------------------------------------------------
    # Pagination
    # ---------------------------------------------------------
    def update_pagination_after_upload(self):
        self.total_pages = max(1, math.ceil(len(self.media_files) / 15))
        self.current_page = 1
        self.refresh_tiles()
        self.update_page_controls()

    def next_page(self):
        if self.current_page < self.total_pages:
            self.current_page += 1
            self.refresh_tiles()
            self.update_page_controls()

    def prev_page(self):
        if self.current_page > 1:
            self.current_page -= 1
            self.refresh_tiles()
            self.update_page_controls()
    
    # ---------------------------------------------------------
    # SEND ALL PENDING POSTS TO CALENDAR (JSON PERSISTENCE)
    # ---------------------------------------------------------
    def send_to_calendar(self):
        """Save all scheduled posts into scheduled_posts.json and clear pending grid."""

        # Load existing JSON or initialize empty
        try:
            with open(SCHEDULED_POSTS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
        except:
            data = {"posts": []}

        posts_list = data.get("posts", [])
        # Create unique batch ID for this upload
        batch_id = str(uuid.uuid4())
        self.last_batch_id = batch_id  # Store so calendar can show Delete Batch button


        # Fallback caption for empty values
        default_test_caption = "Feeling a little cute today… should I tease you more? 😏✨"

        # Append each scheduled media item
        for item in self.media_files:
            ts = item.get("scheduled_time")
            if not ts:
                continue  # Skip unscheduled items (should never happen)

            # Get saved caption or fallback test caption
            caption_value = item.get("caption", "").strip()
            if not caption_value:
                caption_value = default_test_caption

            posts_list.append({
                "persona": self.selected_persona.get(),
                "post_to": item.get("post_to", "main"),
                "channel_id": get_post_channel_id(item.get("post_to", "main")),
                "original_path": item.get("original_path", item["path"]),
                "path": item["path"],
                "teaser_style": item.get("teaser_style", "original"),
                "blur_strength": item.get("blur_strength", 40),
                "caption": caption_value,
                "cta_enabled": item.get("cta_enabled", False),
                "cta_label": item.get("cta_label", ""),
                "cta_destination_type": item.get("cta_destination_type", None),
                "cta_destination_value": item.get("cta_destination_value", ""),
                "scheduled_time": ts.strftime("%Y-%m-%d %H:%M:%S"),
                "is_video": item.get("is_video", False),
                "batch_id": batch_id
            })

        # Write updated post list back to JSON
        with open(SCHEDULED_POSTS_FILE, "w", encoding="utf-8") as f:
            json.dump({"posts": posts_list}, f, indent=4)

        # ---------------------------------------------------------
        # CLEAR ALL PENDING MEDIA FROM THE GRID
        # ---------------------------------------------------------
        self.media_files.clear()
        self.current_page = 1
        self.total_pages = 1

        self.refresh_tiles()
        self.update_page_controls()

        # ---------------------------------------------------------
        # NOW open the calendar AFTER saving + clearing
        # ---------------------------------------------------------
        self.open_calendar_view()

                  
    # ---------------------------------------------------------
    # NEW: Jump to First / Last Page
    # ---------------------------------------------------------
    def goto_first_page(self):
        """Jump to very first page"""
        if self.total_pages > 0:
            self.current_page = 1
            self.refresh_tiles()
            self.update_page_controls()

    def goto_last_page(self):
        """Jump to very last page"""
        if self.total_pages > 0:
            self.current_page = self.total_pages
            self.refresh_tiles()
            self.update_page_controls()


    def update_page_controls(self):
        total_items = len(self.media_files)

        # Update the label
        self.page_label.config(text=f"Page {self.current_page} of {self.total_pages} ({total_items} items)")

        # Enable/disable First + Prev
        if self.current_page > 1:
            self.first_btn.config(state="normal")
            self.prev_btn.config(state="normal")
        else:
            self.first_btn.config(state="disabled")
            self.prev_btn.config(state="disabled")

        # Enable/disable Next + Last
        if self.current_page < self.total_pages:
            self.next_btn.config(state="normal")
            self.last_btn.config(state="normal")
        else:
            self.next_btn.config(state="disabled")
            self.last_btn.config(state="disabled")


    # ---------------------------------------------------------
    # Thumbnail creators (perfect square, no stretching)
    # ---------------------------------------------------------
    def create_image_thumbnail(self, path, size=180):
        try:
            img = Image.open(path)
            w, h = img.size
            min_side = min(w, h)
            left = (w - min_side) // 2
            top = (h - min_side) // 2
            right = left + min_side
            bottom = top + min_side
            img = img.crop((left, top, right, bottom))
            img = img.resize((size, size), Image.LANCZOS)
            return ImageTk.PhotoImage(img)
        except Exception:
            return None

    def create_preview_thumbnail(self, path, size=350):
        try:
            img = Image.open(path)
            w, h = img.size
            min_side = min(w, h)
            left = (w - min_side) // 2
            top = (h - min_side) // 2
            right = left + min_side
            bottom = top + min_side
            img = img.crop((left, top, right, bottom))
            img = img.resize((size, size), Image.LANCZOS)
            return ImageTk.PhotoImage(img)
        except Exception:
            return None

    def create_video_thumbnail(self, path):
        temp = "temp_frame.jpg"
        try:
            subprocess.run([
                "ffmpeg", "-y", "-i", path,
                "-vf", "thumbnail,scale=180:180",
                "-frames:v", "1",
                temp
            ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

            if os.path.exists(temp):
                img = Image.open(temp)
                thumb = ImageTk.PhotoImage(img)
                os.remove(temp)
                return thumb

        except:
            pass

        placeholder = Image.new("RGB", (180, 180), color=(30, 30, 30))
        return ImageTk.PhotoImage(placeholder)
    

    def create_calendar_thumbnail(self, path, size=100):
        """Thumbnail used inside the calendar popup."""
        try:
            img = Image.open(path)
            w, h = img.size
            min_side = min(w, h)
            left = (w - min_side) // 2
            top = (h - min_side) // 2
            right = left + min_side
            bottom = top + min_side
            img = img.crop((left, top, right, bottom))
            img = img.resize((size, size), Image.LANCZOS)
            return ImageTk.PhotoImage(img)
        except:
            placeholder = Image.new("RGB", (size, size), color=(40, 40, 40))
            return ImageTk.PhotoImage(placeholder)


    # ---------------------------------------------------------
    # Sticky Hover Logic
    # ---------------------------------------------------------
    def delayed_hide(self, event=None):
        self.root.after(120, self.check_hide_preview)

    def check_hide_preview(self):
        if not self.preview_win:
            return

        x, y = self.root.winfo_pointerxy()

        root_x = self.root.winfo_rootx()
        root_y = self.root.winfo_rooty()
        root_w = root_x + self.root.winfo_width()
        root_h = root_y + self.root.winfo_height()

        if not (root_x <= x <= root_w and root_y <= y <= root_h):
            self.hide_preview()
            return

        widget = self.root.winfo_containing(x, y)
        if widget and widget.winfo_toplevel() == self.preview_win:
            return

        if widget and any(widget in tile.winfo_children() or widget == tile for tile in self.tile_frames):
            return

        self.hide_preview()

    def show_preview(self, event, data):

        # ---------------------------------------------------------
        # CREATE / CONFIGURE PREVIEW WINDOW
        # ---------------------------------------------------------
        if self.preview_win is None:
            self.preview_win = tk.Toplevel(self.root)
            self.preview_win.overrideredirect(True)
            self.preview_win.attributes("-topmost", True)
            self.preview_win.configure(bg="#1e1e1e")

            # Prevent auto-hide while hovering preview
            self.preview_win.bind("<Enter>", lambda e: None)
            self.preview_win.bind("<Leave>", self.delayed_hide)

        # Clear old widgets
        for w in self.preview_win.winfo_children():
            w.destroy()

        # ---------------------------------------------------------
        # IMAGE PREVIEW
        # ---------------------------------------------------------
        preview = self.create_preview_thumbnail(data["path"])
        img_label = ttk.Label(self.preview_win, image=preview, background="#1e1e1e")
        img_label.image = preview
        img_label.pack(padx=10, pady=(10, 5))

        # ---------------------------------------------------------
        # CAPTION (REAL GPT CAPTION)
        # ---------------------------------------------------------
        caption_text = data.get("caption") or "Generating…"

        ttk.Label(
            self.preview_win,
            text=caption_text,
            foreground="white",
            background="#1e1e1e",
            wraplength=280,
            justify="left",
            font=("Segoe UI Emoji", 10)
        ).pack(padx=10, pady=(0, 12))

        # ---------------------------------------------------------
        # POSITION THE PREVIEW WINDOW
        # ---------------------------------------------------------
        self.preview_win.update_idletasks()

        win_h = self.preview_win.winfo_height()

        tile_x = event.widget.winfo_rootx()
        tile_y = event.widget.winfo_rooty()
        tile_h = event.widget.winfo_height()
        tile_w = event.widget.winfo_width()

        index = self.tile_frames.index(event.widget.master)
        row = index // 5

        # Default: to the right of the tile
        popup_x = tile_x + tile_w + 8

        # Placement logic: top rows → below / bottom rows → above
        if row in (0, 1):
            popup_y = tile_y + tile_h + 8
        else:
            popup_y = tile_y - win_h - 8

        self.preview_win.geometry(f"+{popup_x}+{popup_y}")
        self.preview_win.deiconify()

    def show_caption_menu(self):
        """Opens the dropdown menu right under the caption button."""
        x = self.caption_btn.winfo_rootx()
        y = self.caption_btn.winfo_rooty() + self.caption_btn.winfo_height()
        self.caption_menu.tk_popup(x, y)
    
    def show_caption_menu_for_edit_panel(self, button_widget):
        """Open the same caption dropdown inside the Edit Panel."""
        try:
            x = button_widget.winfo_rootx()
            y = button_widget.winfo_rooty() + button_widget.winfo_height()
            self.caption_menu.tk_popup(x, y)
        finally:
            self.caption_menu.grab_release()


    def handle_write_caption(self):
        """
        Regenerate a flirty, GPT-powered caption for the Edit Panel.
        Uses the same opener system as bulk auto captions.
        """

        # Edit panel must be open
        if not hasattr(self, "edit_win") or self.edit_win is None:
            print("DEBUG: Edit Panel not open.")
            return

        if not hasattr(self, "caption_box") or self.caption_box is None:
            print("DEBUG: Caption box missing.")
            return

        # Persona name influences tone
        try:
            persona = self.selected_persona.get()
        except Exception:
            persona = "Ava"

        # Pick a unique opener
        opener = self.pick_unique_opener()

        # Show temporary status message
        self.caption_box.delete("1.0", tk.END)
        self.caption_box.insert("1.0", "Generating a new caption… ✨")
        try:
            self.edit_win.update_idletasks()
        except Exception:
            pass

        # Build GPT prompt
        prompt_text = (
            f"Start the caption with EXACTLY this opener: '{opener}'\n"
            "Continue naturally from it.\n\n"
            "Rules:\n"
            "- Total caption must be 1–2 sentences ONLY.\n"
            "- Do NOT describe or reference the photo, outfit, pose, or setting.\n"
            "- Tone: teasing, playful, confident, feminine, seductive-but-safe.\n"
            "- Include at least one emoji placed naturally.\n"
            "- No hashtags and no greetings.\n"
            "- Avoid repetitive sentence structures.\n"
            "- Output ONE caption only.\n"
        )

        try:
            response = client.responses.create(
                model="gpt-4.1-mini",
                instructions=(
                    f"You are {persona}, a seductive but tasteful female creator writing "
                    "flirty Telegram captions for a mostly male audience.\n"
                    "Use a confident, warm, teasing tone. Never explicit."
                ),
                input=prompt_text
            )

            caption = (response.output_text or "").strip()
            if not caption:
                raise ValueError("Empty caption from GPT")

        except Exception as e:
            print("ERROR generating caption:", e)
            caption = "Feeling a little dangerous tonight… think you can handle me? 😏🔥"

        # Insert caption into the textbox
        self.caption_box.delete("1.0", tk.END)
        self.caption_box.insert("1.0", caption)

        # Update media item immediately
        if hasattr(self, "current_edit_item") and self.current_edit_item:
            try:
                self.current_edit_item["caption"] = caption
            except Exception:
                pass

   

    def handle_simple_caption(self):
        """Open popup UI for Simple Caption mode."""
        if not hasattr(self, "edit_win") or self.edit_win is None:
            print("DEBUG: Simple Caption requires an open Edit Panel.")
            return
        self.open_simple_caption_popup()
    
    def open_cta_popup(self, tile):
        """Popup UI for editing CTA options."""
        popup = tk.Toplevel(self.edit_win)
        popup.title("CTA Options")
        popup.geometry("420x340")
        popup.configure(bg="#1e1e1e")
        popup.transient(self.edit_win)
        popup.grab_set()

        # ---- Center popup ----
        self.center_popup_over_edit(popup)

        # ---- Enable CTA? ----
        enable_var = tk.BooleanVar(value=tile.get("cta_enabled", False))

        cta_chk = tk.Checkbutton(
            popup,
            text="Enable CTA Button",
            variable=enable_var,
            bg="#1e1e1e",
            fg="white",
            selectcolor="#1e1e1e",
            activebackground="#1e1e1e",
            activeforeground="white",
            font=("Segoe UI", 11)
        )
        cta_chk.pack(pady=(15, 5))

        # ---- CTA Label ----
        tk.Label(
            popup, text="CTA Button Text:", bg="#1e1e1e", fg="white",
            font=("Segoe UI", 10)
        ).pack(pady=(10, 0))

        cta_label_var = tk.StringVar(value=tile.get("cta_label", ""))

        cta_label_entry = tk.Entry(
            popup, textvariable=cta_label_var,
            bg="#2a2a2a", fg="white", insertbackground="white",
            font=("Segoe UI", 10), width=35
        )
        cta_label_entry.pack(pady=5)

        # ---- CTA Destination ----
        tk.Label(
            popup, text="CTA Destination:", bg="#1e1e1e", fg="white",
            font=("Segoe UI", 10)
        ).pack(pady=(10, 0))

        dest_var = tk.StringVar(value=tile.get("cta_destination_type") or "dm")

        destinations = CTA_DESTINATIONS
        dest_menu = ttk.OptionMenu(popup, dest_var, dest_var.get(), *destinations)
        dest_menu.pack(pady=5)

        # ---- Custom URL field (hidden unless selected) ----
        custom_url_var = tk.StringVar(value=tile.get("cta_destination_value", ""))

        custom_label = tk.Label(
            popup, text="Custom URL:", bg="#1e1e1e", fg="white", font=("Segoe UI", 10)
        )
        custom_entry = tk.Entry(
            popup, textvariable=custom_url_var,
            bg="#2a2a2a", fg="white", insertbackground="white",
            font=("Segoe UI", 10), width=35
        )

        # ---- Dynamic Placeholder Logic ----
        def update_visibility(*args):
            dest = dest_var.get()

            if dest == "custom":
                # Custom URL visible
                custom_label.pack(pady=(10, 0))
                custom_entry.pack(pady=5)

                # Reset CTA text (no placeholder here)
                cta_label_var.set("")

            elif dest == "dm":
                custom_label.pack_forget()
                custom_entry.pack_forget()

                # Placeholder suggestion
                cta_label_var.set("Message Me 💋")

            elif dest == "fanvue":
                custom_label.pack_forget()
                custom_entry.pack_forget()

                # Placeholder suggestion
                cta_label_var.set("See More On Fanvue 🔥")

            elif dest == "vault":
                custom_label.pack_forget()
                custom_entry.pack_forget()

                # Placeholder suggestion
                cta_label_var.set(CONTENT_VAULT_BUTTON_TEXT)

            elif dest == "main":
                custom_label.pack_forget()
                custom_entry.pack_forget()

                # Placeholder suggestion
                if not cta_label_var.get().strip() or cta_label_var.get().strip() in AUTO_CTA_BUTTON_TEXTS:
                    cta_label_var.set(MAIN_CHANNEL_BUTTON_TEXT)

        dest_var.trace_add("write", update_visibility)
        update_visibility()

        # ---- SAVE BUTTON ----
        def save_cta_settings():
            tile["cta_enabled"] = enable_var.get()
            tile["cta_label"] = cta_label_var.get().strip()
            tile["cta_destination_type"] = dest_var.get()

            if dest_var.get() == "custom":
                tile["cta_destination_value"] = custom_url_var.get().strip()

            else:
                # Auto-fill based on selected persona
                persona = self.persona_data[self.selected_persona.get()]

                if dest_var.get() == "dm":
                    tile["cta_destination_value"] = persona["telegram_username"]

                elif dest_var.get() == "fanvue":
                    tile["cta_destination_value"] = persona["fanvue_url"]

                elif dest_var.get() == "vault":
                    vault_url = get_cta_destination_url("vault")
                    if not vault_url:
                        messagebox.showerror("Error", "TELEGRAM_CONTENT_VAULT_URL is not configured.")
                        return
                    tile["cta_destination_value"] = vault_url

                elif dest_var.get() == "main":
                    main_url = get_cta_destination_url("main")
                    if not main_url:
                        messagebox.showerror("Error", "TELEGRAM_MAIN_CHANNEL_URL is not configured.")
                        return
                    tile["cta_destination_value"] = main_url

            popup.destroy()

        tk.Button(
            popup,
            text="Save CTA",
            bg="#444444",
            fg="white",
            font=("Segoe UI", 11),
            command=save_cta_settings
        ).pack(pady=20)



    def handle_vision_caption(self):
        print("DEBUG: Smart Vision caption requested")

    def handle_write_caption(self):
        """Open popup for writing a custom caption."""
        if not hasattr(self, "edit_win") or self.edit_win is None:
            print("DEBUG: Write Caption requires an open Edit Panel.")
            return
        self.open_write_caption_popup()

    def open_write_caption_popup(self):
        """Popup that lets user manually write their own caption."""
        popup = tk.Toplevel(self.edit_win)
        popup.title("Write Your Own Caption")
        popup.geometry("420x300")
        popup.configure(bg="#1e1e1e")
        popup.transient(self.edit_win)
        popup.grab_set()

        # ---- Center popup over edit panel ----
        self.center_popup_over_edit(popup)

        tk.Label(
            popup,
            text="Write your caption:",
            bg="#1e1e1e",
            fg="white",
            font=("Segoe UI", 10)
        ).pack(pady=(15, 5))

        text_box = tk.Text(
            popup,
            height=8,
            width=40,
            wrap="word",
            bg="#2a2a2a",
            fg="white",
            insertbackground="white",
            font=("Segoe UI", 10)
        )
        text_box.pack(pady=5)

        def save_caption():
            caption = text_box.get("1.0", tk.END).strip()
            self.caption_box.delete("1.0", tk.END)
            self.caption_box.insert("1.0", caption)
            popup.destroy()

        tk.Button(
            popup,
            text="Save Caption",
            bg="#444444",
            fg="white",
            font=("Segoe UI", 10),
            command=save_caption
        ).pack(pady=15)

    def center_popup_over_edit(self, popup):
        popup.update_idletasks()
        ew = self.edit_win.winfo_width()
        eh = self.edit_win.winfo_height()
        ex = self.edit_win.winfo_rootx()
        ey = self.edit_win.winfo_rooty()
        pw = popup.winfo_width()
        ph = popup.winfo_height()
        x = ex + (ew // 2) - (pw // 2)
        y = ey + (eh // 2) - (ph // 2)
        popup.geometry(f"+{x}+{y}")


    def open_simple_caption_popup(self):
        """Popup for user to describe the image + choose mood for Simple Caption."""
        popup = tk.Toplevel(self.edit_win)
        popup.title("Simple Caption")
        popup.geometry("420x300")
        popup.configure(bg="#1e1e1e")
        popup.transient(self.edit_win)
        popup.grab_set()

        # ---- Center popup over edit panel ----
        self.center_popup_over_edit(popup)

        # ---- Description Label ----
        tk.Label(
            popup,
            text="Describe this image (optional):",
            bg="#1e1e1e",
            fg="white",
            font=("Segoe UI", 10)
        ).pack(pady=(15, 5))

        # ---- Description Box ----
        desc_box = tk.Text(
            popup,
            height=4,
            width=40,
            wrap="word",
            bg="#2a2a2a",
            fg="white",
            insertbackground="white",
            font=("Segoe UI", 10)
        )
        desc_box.pack(pady=5)

        # ---- Mood Dropdown ----
        tk.Label(
            popup,
            text="Choose a mood:",
            bg="#1e1e1e",
            fg="white",
            font=("Segoe UI", 10)
        ).pack(pady=(10, 5))

        mood_var = tk.StringVar(value="Flirty 😘")
        moods = [
            "Flirty 😘",
            "Naughty 🔥",
            "Romantic 💕",
            "Teasing 😈",
            "Playful 🤭",
            "Confident 👑",
            "Soft Girl 🧸",
            "Baddie 😏",
            "Promotional 💥"
        ]

        ttk.OptionMenu(popup, mood_var, moods[0], *moods).pack()

        # ---- Generate Button ----
        def generate_and_insert():
            description = desc_box.get("1.0", tk.END).strip()
            mood = mood_var.get()

            # TODO: Replace with GPT logic
            new_caption = f"(Simple Caption using mood {mood})\n{description}"

            self.caption_box.delete("1.0", tk.END)
            self.caption_box.insert("1.0", new_caption)

            popup.destroy()

        tk.Button(
            popup,
            text="Generate Caption",
            bg="#444444",
            fg="white",
            font=("Segoe UI", 10),
            command=generate_and_insert
        ).pack(pady=15)


    def open_edit_panel(self, data):
        # If coming from the tile grid, hide preview; 
        # if coming from calendar popup, DO NOT hide anything.
        if hasattr(self, "preview_win") and self.preview_win:
            self.hide_preview()

        # Disable hover preview ONLY if tile grid is visible
        if hasattr(self, "tile_frames") and self.tile_frames:
            for tile in self.tile_frames:
                for w in tile.winfo_children():
                    w.unbind("<Enter>")
                    w.unbind("<Leave>")

        # ------------------------------------------------------
        # CREATE LIGHT-THEME EDIT MODAL
        # ------------------------------------------------------
        parent = getattr(self, "edit_parent", self.root)
        self.edit_win = tk.Toplevel(parent)
        self.edit_win.title("Edit Scheduled Post" if "scheduled_time" in data else "Edit Media")
        self.edit_win.configure(bg="#ffffff")

        # Auto-size with a safe minimum
        self.edit_win.minsize(650, 600)

        # Center window
        self.edit_win.update_idletasks()
        w = 700
        h = 780
        x = int((self.edit_win.winfo_screenwidth() / 2) - (w / 2))
        y = int((self.edit_win.winfo_screenheight() / 2) - (h / 2))
        self.edit_win.geometry(f"{w}x{h}+{x}+{y}")

        self.edit_win.transient(self.root)
        self.edit_win.focus_force()

        # ------------------------------------------------------
        # IMAGE PREVIEW (Top-Centered)
        # ------------------------------------------------------
        preview = self.create_preview_thumbnail(data["path"], size=480)
        img_frame = tk.Frame(self.edit_win, bg="#ffffff")
        img_frame.pack(pady=(20, 10))

        lbl_img = tk.Label(img_frame, image=preview, bg="#ffffff")
        lbl_img.image = preview
        lbl_img.pack()

        # ------------------------------------------------------
        # CAPTION TEXT AREA (LIGHT THEME)
        # ------------------------------------------------------
        caption_label = tk.Label(
            self.edit_win,
            text="Caption",
            font=("Segoe UI", 11, "bold"),
            bg="#ffffff",
            fg="#111111"
        )
        caption_label.pack(anchor="w", padx=25, pady=(10, 0))

        existing_caption = data.get("caption", "").strip()
        default_test_caption = "Feeling a little cute today… should I tease you more? 😏✨"
        initial_caption = existing_caption if existing_caption else default_test_caption

        caption_box = tk.Text(
            self.edit_win,
            height=6,
            width=70,
            wrap="word",
            font=("Segoe UI Emoji", 11),
            bg="#ffffff",
            fg="#111111",
            insertbackground="#111111",
            highlightthickness=1,
            highlightbackground="#d0d7de"
        )
        caption_box.insert("1.0", initial_caption)
        caption_box.pack(padx=25, fill="x", pady=(5, 4))

        # Store reference
        self.caption_box = caption_box

        # ------------------------------------------------------
        # CAPTION HELPER TEXT (ITALIC)
        # ------------------------------------------------------
        tk.Label(
            self.edit_win,
            text="You can edit this caption manually. Just type your own caption here and click Save Changes to overwrite it.",
            font=("Segoe UI", 9, "italic"),
            fg="#6b6b6b",
            bg="#ffffff",
            wraplength=600,
            justify="left"
        ).pack(anchor="w", padx=25, pady=(0, 6))


        # ------------------------------------------------------
        # SCHEDULING CONTROLS (Only for scheduled posts)
        # ------------------------------------------------------
        is_scheduled = "scheduled_time" in data

        schedule_frame = tk.Frame(self.edit_win, bg="#ffffff")
        if is_scheduled:
            schedule_frame.pack(fill="x", padx=25, pady=(0, 12))

            tk.Label(
                schedule_frame,
                text="Scheduled Date",
                font=("Segoe UI", 10, "bold"),
                bg="#ffffff",
                fg="#111111"
            ).grid(row=0, column=0, sticky="w")

            tk.Label(
                schedule_frame,
                text="Scheduled Time",
                font=("Segoe UI", 10, "bold"),
                bg="#ffffff",
                fg="#111111"
            ).grid(row=0, column=1, sticky="w", padx=20)

            try:
                ts = datetime.strptime(data["scheduled_time"], "%Y-%m-%d %H:%M:%S")
                existing_date = ts.strftime("%m/%d/%Y")
                existing_time = ts.strftime("%I:%M %p")
            except:
                existing_date = ""
                existing_time = ""

            self.date_entry = tk.Entry(
                schedule_frame,
                font=("Segoe UI", 10),
                bg="#ffffff",
                fg="#111111",
                width=15,
                highlightthickness=1,
                highlightbackground="#d0d7de"
            )
            self.date_entry.insert(0, existing_date)
            self.date_entry.grid(row=1, column=0, pady=5, sticky="w")

            self.time_entry = tk.Entry(
                schedule_frame,
                font=("Segoe UI", 10),
                bg="#ffffff",
                fg="#111111",
                width=15,
                highlightthickness=1,
                highlightbackground="#d0d7de"
            )
            self.time_entry.insert(0, existing_time)
            self.time_entry.grid(row=1, column=1, pady=5, sticky="w", padx=20)


        # ------------------------------------------------------
        # BOTTOM ACTION BAR
        # ------------------------------------------------------
        action_bar = tk.Frame(self.edit_win, bg="#ffffff")
        action_bar.pack(fill="x", padx=25, pady=(10, 15))

        # LEFT SIDE ACTIONS
        left_actions = tk.Frame(action_bar, bg="#ffffff")
        left_actions.pack(side="left")

        tk.Button(
            left_actions,
            text="Replace Media",
            font=("Segoe UI", 10, "bold"),
            bg="#1f2d3d",
            fg="white",
            padx=12,
            pady=6,
            relief="flat",
            command=lambda d=data: self.replace_media(d)
        ).pack(side="left", padx=(0, 10))

        if is_scheduled:
            tk.Button(
                left_actions,
                text="Delete Post",
                font=("Segoe UI", 10, "bold"),
                bg="#1f2d3d",
                fg="white",
                padx=12,
                pady=6,
                relief="flat",
                command=lambda d=data: self.delete_scheduled_post(d)
            ).pack(side="left")


        # RIGHT SIDE SAVE BUTTON
        tk.Button(
            action_bar,
            text="Save Changes",
            font=("Segoe UI", 11, "bold"),
            bg="#4a4a4a",
            fg="white",
            padx=16,
            pady=7,
            relief="flat",
            command=lambda d=data: self.save_edited_post(d)
        ).pack(side="right")


        # Track current editing item
        self.current_edit_item = data
        self.suppress_popup = False


    def replace_media(self, media_item):
        """Allow user to replace the current media with a new file from disk."""
        file_path = filedialog.askopenfilename(
            title="Select Replacement Media",
            filetypes=[("Images & Videos", "*.jpg *.jpeg *.png *.webp *.mp4 *.mov")]
        )

        if not file_path:
            return  # User cancelled

        # Detect type
        ext = os.path.splitext(file_path)[1].lower()
        img_exts = [".jpg", ".jpeg", ".png", ".webp"]
        vid_exts = [".mp4", ".mov"]

        # Update media item
        media_item["path"] = file_path
        media_item["is_video"] = ext in vid_exts

        # Generate new thumbnail
        if ext in img_exts:
            media_item["thumb"] = self.create_image_thumbnail(file_path)
        else:
            media_item["thumb"] = self.create_video_thumbnail(file_path)

        # Update preview inside Edit Panel
        if hasattr(self, "edit_win") and self.edit_win:
            self.edit_win.destroy()
            self.edit_win = None
            self.open_edit_panel(media_item)
       

        # Refresh grid to show updated thumbnail
        self.refresh_tiles()


    def close_edit_panel(self):
        """
        Save caption back into the correct media item inside self.media_files.
        This ensures captions appear in JSON and the calendar popup.
        """

        if hasattr(self, "current_edit_item") and self.current_edit_item:

            # The media item we edited
            edited_item = self.current_edit_item

            # New caption from text box
            new_caption = self.caption_box.get("1.0", tk.END).strip()

            # Apply to the actual list entry
            for item in self.media_files:
                if item is edited_item:
                    item["caption"] = new_caption
                    break

        # Re-enable hover previews
        for tile, media in zip(self.tile_frames, self.media_files):
            for w in tile.winfo_children():
                if media:
                    w.bind("<Enter>", lambda e, d=media: self.show_preview(e, d))
                    w.bind("<Leave>", self.delayed_hide)

        # Close edit window
        if hasattr(self, "edit_win") and self.edit_win:
            self.edit_win.destroy()
            self.edit_win = None

    # def regenerate_caption(self, data):
    #     # Placeholder — soon will call GPT
    #     new_caption = "Mmm… I changed my mind, I think you deserve something even naughtier 😘🔥"
    #     self.caption_box.delete("1.0", tk.END)
    #     self.caption_box.insert("1.0", new_caption)
          
    # ---------------------------------------------------------
    # Render Tiles
    # ---------------------------------------------------------
    def refresh_tiles(self):

        # ---------------------------------------------------------
        # Clear all tiles
        # ---------------------------------------------------------
        for tile in self.tile_frames:
            for widget in tile.winfo_children():
                widget.destroy()

        # ---------------------------------------------------------
        # Determine media on the current page
        # ---------------------------------------------------------
        start = (self.current_page - 1) * 15
        end = self.current_page * 15
        page_media = self.media_files[start:end]

        # ---------------------------------------------------------
        # Render each tile
        # ---------------------------------------------------------
        for tile, data in zip(self.tile_frames, page_media):

            # -----------------------------------------
            # THUMBNAIL (IMAGE or VIDEO PLACEHOLDER)
            # -----------------------------------------
            if data["thumb"]:
                lbl = ttk.Label(tile, image=data["thumb"])
                lbl.image = data["thumb"]
            else:
                lbl = ttk.Label(tile, text="VIDEO", font=("Segoe UI", 12, "bold"))

            lbl.place(relx=0.5, rely=0.32, anchor="center")  # moved slightly up for caption space

            # Hover → Preview popup
            lbl.bind("<Enter>", lambda e, d=data: self.show_preview(e, d))
            lbl.bind("<Leave>", self.delayed_hide)

            # Click → Edit Panel
            lbl.bind("<Button-1>", lambda e, d=data: self.open_edit_panel(d))

            # -----------------------------------------
            # CAPTION (GPT-generated or placeholder)
            # -----------------------------------------
            caption_text = data.get("caption", "")
            caption_label = tk.Label(
                tile,
                text=caption_text,
                font=("Segoe UI", 9),
                bg="#ffffff",
                fg="#000000",
                wraplength=165,     # perfect for 180px tiles
                justify="left"
            )
            caption_label.place(relx=0.5, rely=0.78, anchor="center")

            # -----------------------------------------
            # DATE + TIME OVERLAY (EST)
            # -----------------------------------------
            ts = data.get("scheduled_time")
            if ts:
                mmdd = ts.strftime("%m/%d")
                time_part = ts.strftime("%I:%M %p EST")
                overlay_text = f"{mmdd} • {time_part}"
            else:
                overlay_text = "—"

            time_label = tk.Label(
                tile,
                text=overlay_text,
                bg="#000000",
                fg="white",
                font=("Segoe UI", 9, "bold")
            )
            time_label.place(relx=0.5, rely=0.96, anchor="center")

            
    
    def go_to_next_month(self):
        """Move forward one month in the list of scheduled months."""
        if self.month_index < len(self.month_list) - 1:
            self.month_index += 1

            # Get new month/year
            year, month = self.month_list[self.month_index]
            self.calendar_year = year
            self.calendar_month = month

            # ⭐ CRITICAL LINE — tells calendar NOT to auto-reset
            self.manual_month_change = True

            # Re-render the calendar for the new month
            self.open_calendar_view()  


    def go_to_prev_month(self):
        """Move backward one month in the list of scheduled months."""
        if self.month_index > 0:
            self.month_index -= 1

            # Get new month/year
            year, month = self.month_list[self.month_index]
            self.calendar_year = year
            self.calendar_month = month

            # ⭐ CRITICAL LINE — tells calendar NOT to auto-reset
            self.manual_month_change = True

            # Re-render the calendar for the new month
            self.open_calendar_view()  


# ---------------------------------------------------------
# Run App
# ---------------------------------------------------------
if __name__ == "__main__":
    if "--get-chat" in sys.argv:
        try:
            flag_index = sys.argv.index("--get-chat")
            chat_arg = sys.argv[flag_index + 1]
        except IndexError:
            # PowerShell treats an unquoted @Name token as splatting syntax and
            # removes it before Python sees sys.argv. This preserves the
            # requested vault lookup command: --get-chat @AvaContentVault.
            chat_arg = "@AvaContentVault"

        try:
            print_telegram_chat(chat_arg)
        except Exception as e:
            print(f"getChat failed: {e}")
            sys.exit(1)
        sys.exit(0)

    if "--send-gateway-post" in sys.argv:
        try:
            send_gateway_post(dry_run="--dry-run" in sys.argv)
        except Exception as e:
            print(f"Gateway post failed: {e}")
            sys.exit(1)
        sys.exit(0)

    root = TkinterDnD.Tk()

    import ttkbootstrap as tb
    tb.Style(theme="flatly")    # ← apply theme to existing Tk root

    TelegramBatchScheduler(root)
    root.mainloop()
