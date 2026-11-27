import html
import json
import os
import re
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from playwright.sync_api import sync_playwright

BOT_TOKEN = os.environ["BOT_TOKEN"].strip()
CHAT_ID = os.environ["CHAT_ID"].strip()
THREAD_ID = os.environ.get("THREAD_ID", "").strip()
TOPIC_URL = os.environ["TOPIC_URL"].strip()
TOPIC_LABEL = os.environ.get("TOPIC_LABEL", "Truber Co. — Отчёты").strip()
SEND_TEST = os.environ.get("SEND_TEST", "false").lower() == "true"

STATE_FILE = "state.json"
MAX_TEXT_LEN = 600
MSK = timezone(timedelta(hours=3))


def load_last_id() -> int:
    if not os.path.exists(STATE_FILE):
        return 0
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return int(json.load(f).get("last_id", 0))
    except Exception:
        return 0


def save_last_id(comment_id: int) -> None:
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"last_id": comment_id}, f, indent=2)


def get_base_topic_url() -> str:
    clean = TOPIC_URL.split("?")[0].split("#")[0]
    clean = re.sub(r"/page/\d+/?$", "/", clean)
    return clean.rstrip("/") + "/"


def format_msk_time(iso_date: str) -> str:
    try:
        if iso_date:
            dt = datetime.fromisoformat(iso_date.replace("Z", "+00:00")).astimezone(MSK)
            return dt.strftime("%d.%m.%Y %H:%M")
    except Exception:
        pass
    return datetime.now(MSK).strftime("%d.%m.%Y %H:%M")


def send_telegram(post: dict, is_test: bool = False) -> bool:
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    header = (
        "🧪 <b>[ТЕСТ] Последнее сообщение на форуме</b>"
        if is_test
        else "💬 <b>Новое сообщение на форуме</b>"
    )

    text = (
        f"{header}\n"
        f"📂 <b>Тема:</b> {html.escape(TOPIC_LABEL)}\n"
        f"👤 <b>Автор:</b> <code>{html.escape(post['author'])}</code>\n"
        f"🕒 <b>Время (МСК):</b> {format_msk_time(post['iso_date'])}"
    )

    preview = post["text"].strip()
    if len(preview) > MAX_TEXT_LEN:
        preview = preview[:MAX_TEXT_LEN].strip() + "…"
    if preview:
        text += f"\n\n<blockquote>{html.escape(preview)}</blockquote>"

    payload = {
        "chat_id": CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
        "reply_markup": {
            "inline_keyboard": [[{"text": "🔗 Открыть пост на форуме", "url": post["url"]}]]
        },
    }

    if THREAD_ID.isdigit() and int(THREAD_ID) > 1:
        payload["message_thread_id"] = int(THREAD_ID)

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status == 200
    except urllib.error.HTTPError as e:
        print(f"[Telegram] HTTP {e.code}: {e.read().decode('utf-8', errors='ignore')}")
        return False
    except Exception as e:
        print(f"[Telegram] Ошибка отправки: {e}")
        return False


def fetch_latest_posts(page) -> list[dict]:
    base_url = get_base_topic_url()
    target = f"{base_url}?do=getLastComment"

    page.goto(target, wait_until="domcontentloaded", timeout=45000)
    page.wait_for_selector('article[id^="elComment_"]', timeout=45000)

    return page.evaluate(
        """(baseUrl) => {
            const articles = document.querySelectorAll('article[id^="elComment_"]');
            const out = [];
            articles.forEach(art => {
                const m = (art.id || '').match(/elComment_(\\d+)/);
                if (!m) return;
                const id = Number(m[1]);

                const authorEl =
                    art.querySelector('.cAuthorPane_author a') ||
                    art.querySelector('h3.cAuthorPane_author') ||
                    art.querySelector('.ipsComment_author a');
                const author = authorEl ? authorEl.textContent.trim() : 'Пользователь форума';

                const contentEl = art.querySelector('[data-role="commentContent"]');
                let text = '';
                if (contentEl) {
                    const clone = contentEl.cloneNode(true);
                    clone.querySelectorAll('blockquote.ipsQuote').forEach(q => q.replaceWith('[цитата]\\n'));
                    clone.querySelectorAll('script, style, .ipsQuote_citation').forEach(el => el.remove());
                    clone.querySelectorAll('br').forEach(br => br.replaceWith('\\n'));
                    clone.querySelectorAll('p, div, li').forEach(el => el.appendChild(document.createTextNode('\\n')));
                    text = (clone.textContent || '')
                        .replace(/\\r/g, '')
                        .replace(/[ \\t]+\\n/g, '\\n')
                        .replace(/\\n{3,}/g, '\\n\\n')
                        .trim();
                }

                const timeEl = art.querySelector('time[datetime]');
                const isoDate = timeEl ? timeEl.getAttribute('datetime') : '';

                out.push({
                    id,
                    author,
                    text,
                    iso_date: isoDate,
                    url: `${baseUrl}?do=findComment&comment=${id}`
                });
            });
            return out.sort((a, b) => a.id - b.id);
        }""",
        base_url,
    )


def main():
    launch_kwargs = {
        "headless": True,
        "args": ["--disable-blink-features=AutomationControlled"],
    }
    if os.path.exists("/usr/bin/google-chrome"):
        launch_kwargs["channel"] = "chrome"

    with sync_playwright() as p:
        browser = p.chromium.launch(**launch_kwargs)
        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/130.0.0.0 Safari/537.36"
            ),
            locale="ru-RU",
        )
        page = context.new_page()

        try:
            posts = fetch_latest_posts(page)
            if not posts:
                print("Комментарии на странице не найдены.")
                return

            last_id = load_last_id()

            if SEND_TEST:
                latest = posts[-1]
                if send_telegram(latest, is_test=True):
                    print(f"Тестовый пост #{latest['id']} отправлен.")
                    if last_id == 0:
                        save_last_id(latest["id"])
                return

            if last_id == 0:
                save_last_id(posts[-1]["id"])
                print(f"Первый запуск: запомнен ID #{posts[-1]['id']}. Жду новые посты.")
                return

            new_posts = [post for post in posts if post["id"] > last_id]
            if not new_posts:
                print("Новых постов нет.")
                return

            for post in new_posts:
                if send_telegram(post, is_test=False):
                    save_last_id(post["id"])
                    print(f"Отправлен пост #{post['id']} от {post['author']}")
                else:
                    print(f"Ошибка отправки #{post['id']}, повторю при следующем запуске.")
                    break
        finally:
            browser.close()


if __name__ == "__main__":
    main()
