"""Render a short Hebrew demo video (MP4) from the submitted plan and trace files."""

import json
import sys
from pathlib import Path

import imageio_ffmpeg
from bidi.algorithm import get_display
from PIL import Image, ImageDraw, ImageFont


HERE = Path(__file__).resolve().parent
OUTPUTS = HERE.parent / "outputs"
VIDEO = HERE / "demo.mp4"
WIDTH, HEIGHT = 1280, 720
FPS = 10
MARGIN = 64
FONT_DIR = Path("C:/Windows/Fonts")

BACKGROUND = "#0B1220"
PANEL = "#132139"
BORDER = "#1E293B"
INK = "#E5E7EB"
MUTED = "#94A3B8"
SKY = "#38BDF8"
GREEN = "#34D399"
AMBER = "#FBBF24"
ROSE = "#FB7185"
VIOLET = "#A78BFA"

ACTION_COLORS = {
    "propose": (SKY, "#082F49"),
    "veto": (ROSE, "#4C0519"),
    "revise": (AMBER, "#451A03"),
    "approve": (GREEN, "#052E16"),
    "escalate": (VIOLET, "#2E1065"),
}
AGENT_COLORS = {
    "travel_agent": "#E2E8F0",
    "logistics": "#C4B5FD",
    "itinerary": "#7DD3FC",
    "budget": "#FCD34D",
}
AGENT_LABELS = {
    "travel_agent": "TravelAgent",
    "logistics": "LogisticsAgent",
    "itinerary": "ItineraryAgent",
    "budget": "BudgetAgent",
}
SCENARIO_TITLES = {"s1": "יוצאים לדרך", "s2": "סוף שבוע עמוס", "s3": "האותיות הקטנות", "s4": "דרישות ההנהלה"}


def font(size: int, *, bold: bool = False, mono: bool = False) -> ImageFont.FreeTypeFont:
    if mono:
        path = FONT_DIR / ("consolab.ttf" if bold else "consola.ttf")
        if not path.exists():
            path = FONT_DIR / "arialbd.ttf"
    else:
        path = FONT_DIR / ("arialbd.ttf" if bold else "arial.ttf")
    return ImageFont.truetype(str(path), size)


def rtl(text: str) -> str:
    """Put logical Hebrew text in visual order for left-to-right drawing."""
    return get_display(text, base_dir="R")


def wrap(draw: ImageDraw.ImageDraw, text: str, face: ImageFont.FreeTypeFont, max_width: int) -> list[str]:
    lines, current = [], ""
    for word in text.split():
        candidate = f"{current} {word}".strip()
        if current and draw.textlength(rtl(candidate), font=face) > max_width:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines or [""]


def paragraph(
    draw: ImageDraw.ImageDraw, text: str, face: ImageFont.FreeTypeFont, fill: str,
    *, right: int, top: int, max_width: int, line_gap: int = 10,
) -> int:
    y = top
    for line in wrap(draw, text, face, max_width):
        draw.text((right - draw.textlength(rtl(line), font=face), y), rtl(line), font=face, fill=fill)
        y += face.size + line_gap
    return y


def centered(draw: ImageDraw.ImageDraw, text: str, face: ImageFont.FreeTypeFont, fill: str, y: int) -> None:
    draw.text((WIDTH // 2, y), rtl(text), font=face, fill=fill, anchor="mm")


def label(draw: ImageDraw.ImageDraw, text: str, face: ImageFont.FreeTypeFont, fill: str, *, right: int, top: int) -> None:
    draw.text((right - draw.textlength(rtl(text), font=face), top), rtl(text), font=face, fill=fill)


def chip(
    draw: ImageDraw.ImageDraw, text: str, face: ImageFont.FreeTypeFont,
    *, right: int, top: int, background: str, ink: str, pad_x: int = 12, pad_y: int = 6,
) -> int:
    rendered = rtl(text)
    width = draw.textlength(rendered, font=face)
    box = (right - width - 2 * pad_x, top, right, top + face.size + 2 * pad_y)
    draw.rounded_rectangle(box, radius=10, fill=background)
    draw.text((box[0] + pad_x, top + pad_y - 3), rendered, font=face, fill=ink)
    return int(box[0])


def new_slide() -> tuple[Image.Image, ImageDraw.ImageDraw]:
    image = Image.new("RGB", (WIDTH, HEIGHT), BACKGROUND)
    return image, ImageDraw.Draw(image)


def heading(draw: ImageDraw.ImageDraw, text: str, subtitle: str = "") -> int:
    draw.rectangle((MARGIN, 54, MARGIN + 6, 104), fill=SKY)
    label(draw, text, font(34, bold=True), INK, right=WIDTH - MARGIN, top=52)
    if subtitle:
        label(draw, subtitle, font(20), MUTED, right=WIDTH - MARGIN, top=104)
        return 158
    return 124


def row(
    draw: ImageDraw.ImageDraw, cells: list[str], widths: list[int], colors: list[str],
    face: ImageFont.FreeTypeFont, *, right: int, top: int,
) -> None:
    edge = right
    for text, width, color in zip(cells, widths, colors):
        rendered = rtl(text)
        draw.text((edge - draw.textlength(rendered, font=face), top), rendered, font=face, fill=color)
        edge -= width


def load(scenario_id: str) -> tuple[dict, list[dict]]:
    plan = json.loads((OUTPUTS / f"trip_plan_{scenario_id}.json").read_text(encoding="utf-8"))
    trace = json.loads((OUTPUTS / f"trace_{scenario_id}.json").read_text(encoding="utf-8"))
    return plan, trace


def slide_title() -> Image.Image:
    image, draw = new_slide()
    draw.rectangle((0, 0, WIDTH, 8), fill=SKY)
    draw.text((WIDTH // 2, 240), "The Trip Quest", font=font(72, bold=True), fill=INK, anchor="mm")
    centered(draw, "צוות סוכני AI שמתכנן טיול של חמישה ימים לחמישה מטיילים", font(30, bold=True), SKY, 340)
    centered(draw, "TravelAgent · LogisticsAgent · ItineraryAgent · BudgetAgent", font(24), INK, 398)
    centered(draw, "Python · Amazon Bedrock · Claude Haiku 4.5 · Structured Outputs", font(22), MUTED, 444)
    draw.rounded_rectangle((WIDTH // 2 - 430, 512, WIDTH // 2 + 430, 574), radius=16, fill=PANEL, outline=BORDER)
    centered(draw, "4 תרחישים · 326 בדיקות · 8 קובצי פלט שעברו את הבודק הרשמי", font(22), GREEN, 543)
    centered(draw, "תצוגת הדגמה קצרה", font(18), MUTED, 630)
    return image


def slide_team() -> Image.Image:
    image, draw = new_slide()
    top = heading(draw, "הצוות והזרימה", "המודל בוחר מזהים מתפריט שהקוד בונה; כל תוצר נבדק מול חבילת הנתונים")

    def box(x: int, y: int, w: int, h: int, title: str, subtitle: str, color: str) -> tuple[int, int]:
        draw.rounded_rectangle((x, y, x + w, y + h), radius=14, fill=PANEL, outline=color, width=2)
        draw.text((x + w // 2, y + 20), title, font=font(20, bold=True), fill=INK, anchor="mm")
        if subtitle:
            draw.text((x + w // 2, y + h - 20), rtl(subtitle), font=font(15), fill=MUTED, anchor="mm")
        return x + w // 2, y + h

    lead_x, lead_bottom = box(250, 196, 300, 78, "TravelAgent", "מתזמר · וטו · תיקונים · הסלמה", SKY)
    centers = []
    for x, name, subtitle, color in (
        (64, "LogisticsAgent", "יעד · טיסות · מלון · מסמכים", VIOLET),
        (300, "ItineraryAgent", "פעילויות · ימים · משתתפים", SKY),
        (536, "BudgetAgent", "עלויות · תקרות · חיסכון", AMBER),
    ):
        specialist_x, _ = box(x, 372, 200, 74, name, subtitle, color)
        centers.append(specialist_x)
    for x in centers:
        draw.line((lead_x, lead_bottom, x, 372), fill=MUTED, width=2)
        draw.polygon([(x, 372), (x - 7, 372 - 12), (x + 7, 372 - 12)], fill=MUTED)
    draw.text((lead_x + 16, 318), "propose · review · revise", font=font(14, mono=True), fill=MUTED)
    label(draw, "כל הודעה עוברת דרך TravelAgent ונרשמת ביומן הריצה", font(18), MUTED, right=736, top=486)

    bullets = [
        "תפריט מועמדים ממוקד נבנה בקוד; המודל בוחר רק מזהים מהתפריט",
        "כל תוצר נבדק מול חבילת הנתונים: validate_plan, תמחור מחדש, שבת, מדרגות ותזונה",
        "וטו עובר לסוכן האחראי כתיקון ממוקד — עד שלושה סבבים, ואז הסלמה",
        "אי־היתכנות: שאלה אחת לנועה, לפחות שתי חלופות מלאות ומאומתות",
        "Structured Outputs native לכל ארבעת חוזי ההחלטה",
    ]
    y = top + 8
    for bullet in bullets:
        draw.text((WIDTH - MARGIN - draw.textlength("•", font=font(22)), y), "•", font=font(22), fill=SKY)
        y = paragraph(draw, bullet, font(20), INK, right=WIDTH - MARGIN - 26, top=y, max_width=470, line_gap=9)
        y += 14
    return image


def slide_trace() -> Image.Image:
    plan, trace = load("s1")
    image, draw = new_slide()
    rounds = max(event["round"] for event in trace)
    top = heading(
        draw, "וטו ותיקון — תרחיש s1",
        f"אילת · {plan['budget']['total']:,} ₪ · {rounds} סבבים · {len(trace)} אירועים ביומן הריצה",
    )
    chip_face = font(15, bold=True)
    step_face = font(17, bold=True)
    summary_face = font(17)
    y = top
    for event in trace:
        right = WIDTH - MARGIN
        step_text = str(event["step"])
        draw.text((right - draw.textlength(step_text, font=step_face), y + 9), step_text, font=step_face, fill=MUTED)
        edge = chip(
            draw, AGENT_LABELS.get(event["agent"], event["agent"]), chip_face, right=right - 40, top=y + 3,
            background=PANEL, ink=AGENT_COLORS.get(event["agent"], INK), pad_x=10,
        )
        action_bg, action_ink = ACTION_COLORS.get(event["action"], (PANEL, INK))
        edge = chip(draw, event["action"], chip_face, right=edge - 10, top=y + 3, background=action_bg, ink=action_ink, pad_x=10)
        max_width = edge - 18 - MARGIN
        lines = wrap(draw, event["summary"], summary_face, max_width)
        summary_line = lines[0] + ("…" if len(lines) > 1 else "")
        draw.text(
            (edge - 18 - draw.textlength(rtl(summary_line), font=summary_face), y + 7),
            rtl(summary_line), font=summary_face, fill=INK,
        )
        y += 46
    label(draw, "בסוף: travel_agent approve — התוכנית עברה validate_plan נקי", font(18), GREEN, right=WIDTH - MARGIN, top=min(y + 12, 664))
    return image


def slide_results() -> Image.Image:
    image, draw = new_slide()
    top = heading(
        draw, "ארבעת התרחישים — תוצאות",
        "כל קובץ נכתב על ידי הצוות לאחר אימות; הבודק הרשמי מחזיר: הכול עבר. אפשר להגיש.",
    )
    right = WIDTH - MARGIN
    widths = [330, 150, 90, 150, 100, 110]
    row(draw, ["תרחיש", "סטטוס", "יעד", "עלות", "סבבים", "אירועים"], widths, [MUTED] * 6, font(18, bold=True), right=right, top=top)
    draw.line((right - sum(widths), top + 34, right, top + 34), fill=BORDER, width=2)
    y = top + 46
    for scenario_id, title in SCENARIO_TITLES.items():
        plan, trace = load(scenario_id)
        feasible = plan["status"] == "feasible"
        cells = [
            f"{scenario_id} — {title}",
            plan["status"],
            plan.get("destination") or "—",
            f"{plan['budget']['total']:,} ₪" if feasible else "—",
            str(max(event["round"] for event in trace)),
            str(len(trace)),
        ]
        colors = [INK, GREEN if feasible else VIOLET, INK, INK, MUTED, MUTED]
        row(draw, cells, widths, colors, font(20), right=right, top=y)
        y += 44
    draw.line((right - sum(widths), y + 4, right, y + 4), fill=BORDER, width=2)
    notes = [
        "s1 ו־s3: וטו של הסוכן הראשי על הבדיקה הכוללת → תיקון ממוקד במסלול → אישור בסבב 2",
        "s2: תוכנית מאושרת בסבב אחד; הפשרה על שקט של נועה מתועדת ב־tradeoffs",
        "s4: infeasible — 3 אילוצים מופרים בעברית, שאלה אחת לנועה ו־4 חלופות מאומתות",
        "כל תוכנית עברה validate_plan נקי, עלות שחושבה מחדש מהקטלוג ותקרות בתוקף",
    ]
    y += 24
    for note in notes:
        draw.text((right - draw.textlength("•", font=font(22)), y), "•", font=font(22), fill=SKY)
        y = paragraph(draw, note, font(19), INK, right=right - 26, top=y, max_width=WIDTH - 2 * MARGIN - 26, line_gap=8)
        y += 8
    return image


def slide_escalation() -> Image.Image:
    plan, _ = load("s4")
    image, draw = new_slide()
    top = heading(
        draw, "s4 — אי־היתכנות והסלמה לנועה",
        "אין תוכנית שעומדת בכל האילוצים; הסוכן הראשי עוצר ושואל את נועה שאלה אחת",
    )
    right = WIDTH - MARGIN
    y = top
    label(draw, "אילוצים מופרים", font(22, bold=True), AMBER, right=right, top=y)
    y += 34
    for item in plan["violated_constraints"]:
        draw.text((right - draw.textlength("•", font=font(20)), y), "•", font=font(20), fill=AMBER)
        y = paragraph(draw, item, font(18), INK, right=right - 24, top=y, max_width=WIDTH - 2 * MARGIN - 24, line_gap=6)
        y += 2
    y += 8
    label(draw, "השאלה לנועה", font(22, bold=True), VIOLET, right=right, top=y)
    y += 34
    y = paragraph(draw, plan["question_for_human"], font(19), INK, right=right, top=y, max_width=WIDTH - 2 * MARGIN, line_gap=6)
    y += 12
    alternatives = plan["alternatives"]
    label(draw, f"חלופות מלאות ומאומתות ({len(alternatives)})", font(22, bold=True), GREEN, right=right, top=y)
    y += 38
    widths = [210, 100, 430, 160]
    row(draw, ["relaxes", "יעד", "מטיילים", "עלות"], widths, [MUTED] * 4, font(17, bold=True), right=right, top=y)
    draw.line((right - sum(widths), y + 28, right, y + 28), fill=BORDER, width=2)
    y += 36
    for alternative in alternatives:
        row(
            draw,
            [
                ", ".join(alternative["relaxes"]),
                alternative["destination"],
                ", ".join(alternative.get("traveler_ids") or ["כל המטיילים"]),
                f"{alternative['budget']['total']:,} ₪",
            ],
            widths, [AMBER, INK, INK, INK], font(18), right=right, top=y,
        )
        y += 34
    return image


def slide_run() -> Image.Image:
    image, draw = new_slide()
    top = heading(draw, "איך מריצים ומאמתים", "הכול ניתן לשחזור מקבצי הפלט ומחבילת הנתונים")
    draw.rounded_rectangle((MARGIN, top, 660, top + 236), radius=16, fill=PANEL, outline=BORDER, width=2)
    commands = [
        "cd your_solution/yourProjectCode",
        ".venv\\Scripts\\python.exe main.py run --all",
        "py -3 instructions_and_data/",
        "    selfValidationTool/validate.py",
        ".venv\\Scripts\\python.exe -m pytest -q",
    ]
    mono = font(18, mono=True)
    y = top + 24
    for command in commands:
        draw.text((MARGIN + 24, y), command, font=mono, fill=INK)
        y += 38
    chip(
        draw, "הכול עבר. אפשר להגיש.", font(20, bold=True), right=660, top=top + 262,
        background=GREEN, ink="#052E16", pad_x=18, pad_y=10,
    )
    bullets = [
        "main.py run --all — מפעיל את הצוות על ארבעת התרחישים",
        "נכתב זוג לכל תרחיש: trip_plan_<id>.json ו־trace_<id>.json",
        "קובץ נכתב רק לאחר אימות סכימה, אילוצים ותקינות היומן",
        "326 בדיקות אוטומטיות, רובן עם לקוח AWS מדומה וללא עלות",
        "הבודק הרשמי של PLACE IL משמש כבדיקת קבלה עצמאית",
    ]
    y = top + 4
    for bullet in bullets:
        draw.text((WIDTH - MARGIN - draw.textlength("•", font=font(22)), y), "•", font=font(22), fill=SKY)
        y = paragraph(draw, bullet, font(20), INK, right=WIDTH - MARGIN - 26, top=y, max_width=440, line_gap=9)
        y += 14
    centered(draw, "תצוגת הדגמה הופקה אוטומטית מקבצי your_solution/outputs", font(16), MUTED, 690)
    return image


def slide_closing() -> Image.Image:
    image, draw = new_slide()
    draw.rectangle((0, HEIGHT - 8, WIDTH, HEIGHT), fill=SKY)
    draw.text((WIDTH // 2, 268), "The Trip Quest", font=font(64, bold=True), fill=INK, anchor="mm")
    centered(draw, "github.com/AmitYitshaki/The-Trip-Quest", font(26), SKY, 356)
    centered(draw, "תודה!", font(42, bold=True), INK, 446)
    centered(draw, "הסרטון הופק אוטומטית מקבצי הפלט של ארבעת התרחישים", font(20), MUTED, 520)
    return image


SLIDES = (
    (slide_title, 5),
    (slide_team, 11),
    (slide_trace, 13),
    (slide_results, 10),
    (slide_escalation, 13),
    (slide_run, 10),
    (slide_closing, 6),
)


def main() -> None:
    preview_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    if preview_dir is not None:
        preview_dir.mkdir(parents=True, exist_ok=True)
    rendered = []
    for index, (factory, seconds) in enumerate(SLIDES, 1):
        image = factory()
        if preview_dir is not None:
            image.save(preview_dir / f"slide-{index}.png")
        rendered.append((image, seconds))
    writer = imageio_ffmpeg.write_frames(
        str(VIDEO), (WIDTH, HEIGHT), fps=FPS, codec="libx264", pix_fmt_out="yuv420p", quality=7,
    )
    writer.send(None)
    for image, seconds in rendered:
        frame = image.convert("RGB").tobytes()
        for _ in range(int(seconds * FPS)):
            writer.send(frame)
    writer.close()
    total = sum(seconds for _, seconds in rendered)
    print(f"written {VIDEO} ({total}s, {VIDEO.stat().st_size / 1024:.0f} KiB)")


if __name__ == "__main__":
    main()
