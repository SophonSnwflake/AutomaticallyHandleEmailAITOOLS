#!/usr/bin/env python3
"""
Email Agent — 每日邮件 AI 分析助手
用法: python email_agent.py [--count 20] [--days 1]
"""
 
import imaplib
import email
import json
import argparse
import sys
from email.header import decode_header
from datetime import datetime, timedelta
from pathlib import Path
 
from openai import OpenAI
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from dotenv import load_dotenv
import os
 
load_dotenv()
console = Console()
 
# ── 配置 ─────────────────────────────────────────────────────────────────────
IMAP_SERVER  = os.getenv("IMAP_SERVER", "imap.163.com")
IMAP_PORT    = int(os.getenv("IMAP_PORT", 993))
EMAIL_ADDR   = os.getenv("EMAIL_ADDR", "")
EMAIL_PASS   = os.getenv("EMAIL_PASS", "")
DEEPSEEK_KEY = os.getenv("DEEPSEEK_API_KEY", "")
OUTPUT_DIR   = Path(os.getenv("OUTPUT_DIR", str(Path.home() / "email_reports")))
 
# ── 工具函数 ──────────────────────────────────────────────────────────────────
 
def decode_str(s: str | None) -> str:
    if not s:
        return ""
    parts = decode_header(s)
    result = []
    for chunk, charset in parts:
        if isinstance(chunk, bytes):
            result.append(chunk.decode(charset or "utf-8", errors="replace"))
        else:
            result.append(chunk)
    return "".join(result).strip()
 
 
def get_body(msg: email.message.Message) -> str:
    if msg.is_multipart():
        for part in msg.walk():
            ct = part.get_content_type()
            cd = str(part.get("Content-Disposition", ""))
            if ct == "text/plain" and "attachment" not in cd:
                payload = part.get_payload(decode=True)
                charset = part.get_content_charset() or "utf-8"
                return payload.decode(charset, errors="replace")
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            return payload.decode(charset, errors="replace")
    return ""
 
 
# ── 读取邮件 ──────────────────────────────────────────────────────────────────
 
def fetch_emails(count: int = 20, days: int | None = None) -> list[dict]:
    console.print(f"[dim]正在连接 {IMAP_SERVER}...[/dim]")
    try:
        mail = imaplib.IMAP4_SSL(IMAP_SERVER, IMAP_PORT)
        mail.login(EMAIL_ADDR, EMAIL_PASS)
        tag = mail._new_tag()
        mail.send(f'{tag.decode()} ID ("name" "email_agent" "version" "1.0")\r\n'.encode())
        mail.readline()
    except imaplib.IMAP4.error as e:
        console.print(f"[red]登录失败：{e}[/red]")
        console.print("[yellow]请检查 .env 中的 EMAIL_ADDR / EMAIL_PASS（163邮箱要用授权码，不是登录密码）[/yellow]")
        sys.exit(1)
 
    status, data = mail.select('"INBOX"')  # 加引号
    console.print(f"[dim]select 状态: {status} {data}[/dim]")
 
    if days:
        since = (datetime.now() - timedelta(days=days)).strftime("%d-%b-%Y")
        _, ids = mail.search(None, f'SINCE "{since}"')
    else:
        _, ids = mail.search(None, "ALL")
 
    all_ids = ids[0].split()
    target_ids = all_ids[-count:] if len(all_ids) > count else all_ids
    console.print(f"[dim]共找到 {len(all_ids)} 封邮件，分析最新 {len(target_ids)} 封[/dim]")
 
    emails = []
    for eid in reversed(target_ids):
        _, data = mail.fetch(eid, "(RFC822)")
        msg = email.message_from_bytes(data[0][1])
 
        subject = decode_str(msg["Subject"]) or "(无主题)"
        sender  = decode_str(msg["From"])
        date    = msg.get("Date", "")
        body    = get_body(msg)[:3000]
 
        # 格式化日期
        try:
            from email.utils import parsedate_to_datetime
            dt = parsedate_to_datetime(date)
            date_str = f"{dt.month}月{dt.day}日 {dt.strftime('%H:%M')}"
        except Exception:
            date_str = date[:16]
 
        emails.append({
            "subject": subject,
            "sender":  sender,
            "date":    date_str,
            "body":    body,
        })
 
    mail.logout()
    return emails
 
 
# ── AI 分析 ───────────────────────────────────────────────────────────────────
 
SYSTEM_PROMPT = """你是一个大学生的邮件分析助手。用户是西交利物浦大学（XJTLU）的本科生。
 
你会收到一批邮件的 JSON 数据，请对每封邮件进行分析，返回 **纯 JSON 数组**，不要有任何其他文字、解释或代码块标记。
 
每个元素的字段：
- subject: 邮件主题（原文）
- sender: 请直接填入“MySelf”这个单词
- date: 直接复制输入中的 date 字段
- priority: "high" | "medium" | "low" | "info"
  · high   = 今天必须处理，或有明确截止日期在 48h 内
  · medium = 本周需要处理，或需要回复
  · low    = 有用信息但不紧急
  · info   = 纯通知/广告/系统邮件，无需操作
- summary: 中文摘要（≤60字），说明邮件核心内容, 其中包括关键信息点，如截止日期、地点信息，重要事项等，如果是考试通知，请特别指出考试时间、地点、考试需要携带的物品，考试形式（线上/线下）等信息，并且直接划入紧急优先级。
- action: 建议操作（≤20字），若无需操作则为 null
- deadline: 提取到的截止日期（如 "5月28日"），否则为 null
- needs_reply: 是否需要回复 (true/false)
 
按 priority 排序：high → medium → low → info。
仅返回 JSON 数组。"""
 
 
def analyze_emails(emails: list[dict]) -> list[dict]:
    client = OpenAI(
        api_key=DEEPSEEK_KEY,
        base_url="https://api.deepseek.com",
    )
    console.print("[dim]正在请求 DeepSeek 分析...[/dim]")
    resp = client.chat.completions.create(
        model="deepseek-chat",
        max_tokens=4000,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user",   "content": f"请分析以下 {len(emails)} 封邮件：\n\n{json.dumps(emails, ensure_ascii=False)}"},
        ],
    )
    raw = resp.choices[0].message.content.strip()
    raw = raw.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    return json.loads(raw)
 
 
# ── 终端输出 ──────────────────────────────────────────────────────────────────
 
PRIORITY_STYLE = {
    "high":   ("red",    "🔴", "紧急"),
    "medium": ("yellow", "🟡", "重要"),
    "low":    ("green",  "🟢", "一般"),
    "info":   ("blue",   "🔵", "通知"),
}
 
 
def print_results(results: list[dict]):
    counts = {p: 0 for p in PRIORITY_STYLE}
    for r in results:
        counts[r.get("priority", "info")] += 1
 
    console.print()
    console.rule("[bold]邮件 AI 分析报告[/bold]")
 
    stat_table = Table(box=None, show_header=False, padding=(0, 2))
    for _ in PRIORITY_STYLE:
        stat_table.add_column(no_wrap=True)
    stat_table.add_row(*[
        f"[{color}]{emoji} {label}: {counts[p]}[/{color}]"
        for p, (color, emoji, label) in PRIORITY_STYLE.items()
    ])
    console.print(stat_table)
    console.print()
 
    for r in results:
        p = r.get("priority", "info")
        color, emoji, label = PRIORITY_STYLE.get(p, ("white", "⚪", p))
 
        title = f"[{color}]{emoji} [{label}][/{color}]  {r['subject']}"
        if r.get("deadline"):
            title += f"  [red bold]⏰ {r['deadline']}[/red bold]"
        if r.get("needs_reply"):
            title += "  [cyan]↩ 需回复[/cyan]"
 
        body_lines = [
            f"[dim]{r['sender']}  ·  {r['date']}[/dim]",
            r["summary"],
        ]
        if r.get("action"):
            body_lines.append(f"[dim]→ 建议：[/dim]{r['action']}")
 
        console.print(Panel(
            "\n".join(body_lines),
            title=title,
            title_align="left",
            border_style=color,
            padding=(0, 1),
        ))
 
    console.print()
 
 
# ── Markdown 导出 ─────────────────────────────────────────────────────────────
 
def save_markdown(results: list[dict]) -> Path:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    today = datetime.now().strftime("%Y-%m-%d")
    now   = datetime.now().strftime("%Y-%m-%d %H:%M")
    now_str = datetime.now().strftime("%Y-%m-%d_%H-%M")
    path = OUTPUT_DIR / f"email_report_{now_str}.md"
 
    counts = {p: 0 for p in PRIORITY_STYLE}
    for r in results:
        counts[r.get("priority", "info")] += 1
 
    lines = [
        f"# 邮件日报 · {today}",
        f"\n生成时间：{now}　共分析 {len(results)} 封邮件\n",
        "| 🔴 紧急 | 🟡 重要 | 🟢 一般 | 🔵 通知 |",
        "|:---:|:---:|:---:|:---:|",
        f"| {counts['high']} | {counts['medium']} | {counts['low']} | {counts['info']} |",
        "",
    ]
 
    for p, (_, emoji, label) in PRIORITY_STYLE.items():
        group = [r for r in results if r.get("priority") == p]
        if not group:
            continue
        lines.append(f"\n## {emoji} {label}\n")
        for r in group:
            tags = []
            if r.get("deadline"):    tags.append(f"⏰ `{r['deadline']}`")
            if r.get("needs_reply"): tags.append("↩ 需回复")
            tag_str = "  " + "  ".join(tags) if tags else ""
            lines += [
                f"### {r['subject']}{tag_str}",
                f"- **发件人**：{r['sender']}",
                f"- **时间**：{r['date']}",
                f"- **摘要**：{r['summary']}",
                *([ f"- **建议**：{r['action']}" ] if r.get("action") else []),
                "",
            ]
 
    path.write_text("\n".join(lines), encoding="utf-8")
    return path
 
 
# ── 入口 ──────────────────────────────────────────────────────────────────────
 
def main():
    parser = argparse.ArgumentParser(description="邮件 AI 分析助手")
    parser.add_argument("--count", type=int, default=20, help="读取邮件数量（默认 20）")
    parser.add_argument("--days",  type=int, default=None, help="只读取最近 N 天的邮件")
    args = parser.parse_args()
 
    if not EMAIL_ADDR or not EMAIL_PASS:
        console.print("[red]请在 .env 中配置 EMAIL_ADDR 和 EMAIL_PASS[/red]")
        sys.exit(1)
    if not DEEPSEEK_KEY:
        console.print("[red]请在 .env 中配置 DEEPSEEK_API_KEY[/red]")
        sys.exit(1)
 
    emails = fetch_emails(count=args.count, days=args.days)
    if not emails:
        console.print("[yellow]没有找到邮件[/yellow]")
        return
 
    results = analyze_emails(emails)
    print_results(results)
 
    md_path = save_markdown(results)
    console.print(f"[dim]✓ 报告已保存至 {md_path}[/dim]\n")
 
 
if __name__ == "__main__":
    main()
 