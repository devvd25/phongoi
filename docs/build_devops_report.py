from __future__ import annotations

import math
import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK, WD_LINE_SPACING
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Inches, Pt, RGBColor


ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
ASSETS = DOCS / "devops_report_assets"
OUT = DOCS / "Bao_cao_trien_khai_DevOps_Docker_AWS_EC2_Phong_Oi.docx"

NAVY = "17365D"
BLUE = "2F5597"
LIGHT_BLUE = "EAF1F8"
PALE_BLUE = "F4F7FB"
ORANGE = "F05A0B"
GREEN = "2E7D32"
RED = "C62828"
GRAY = "667085"
LIGHT_GRAY = "E5E7EB"
BLACK = "000000"
WHITE = "FFFFFF"


def font_path(bold: bool = False) -> str:
    candidate = Path("C:/Windows/Fonts/arialbd.ttf" if bold else "C:/Windows/Fonts/arial.ttf")
    if candidate.exists():
        return str(candidate)
    return "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"


def pil_font(size: int, bold: bool = False):
    return ImageFont.truetype(font_path(bold), size)


def pil_color(value: str) -> str:
    return value if value.startswith("#") else "#" + value


def wrap(draw: ImageDraw.ImageDraw, text: str, font, width: int) -> list[str]:
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        trial = (current + " " + word).strip()
        if draw.textbbox((0, 0), trial, font=font)[2] <= width:
            current = trial
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def rounded_box(draw, xy, title, body="", fill=WHITE, outline=BLUE, title_fill=None, width=3):
    x1, y1, x2, y2 = xy
    draw.rounded_rectangle(xy, radius=18, fill=pil_color(fill), outline=pil_color(outline), width=width)
    title_font = pil_font(28, True)
    body_font = pil_font(22)
    if title_fill:
        draw.rounded_rectangle((x1, y1, x2, y1 + 55), radius=18, fill=pil_color(title_fill), outline=pil_color(title_fill))
        draw.rectangle((x1, y1 + 35, x2, y1 + 55), fill=pil_color(title_fill))
        title_color = WHITE
        title_y = y1 + 13
    else:
        title_color = NAVY
        title_y = y1 + 18
    title_lines = wrap(draw, title, title_font, x2 - x1 - 28)
    for idx, line in enumerate(title_lines[:2]):
        bbox = draw.textbbox((0, 0), line, font=title_font)
        draw.text(((x1 + x2 - (bbox[2] - bbox[0])) / 2, title_y + idx * 32), line, font=title_font, fill="#" + title_color)
    if body:
        body_y = y1 + (72 if title_fill else 65 + 24 * max(0, len(title_lines) - 1))
        for idx, line in enumerate(wrap(draw, body, body_font, x2 - x1 - 32)[:7]):
            draw.text((x1 + 16, body_y + idx * 30), line, font=body_font, fill="#263238")


def arrow(draw, start, end, color=BLUE, width=5, label=None):
    sx, sy = start
    ex, ey = end
    draw.line((sx, sy, ex, ey), fill=pil_color(color), width=width)
    angle = math.atan2(ey - sy, ex - sx)
    size = 16
    p1 = (ex - size * math.cos(angle - 0.55), ey - size * math.sin(angle - 0.55))
    p2 = (ex - size * math.cos(angle + 0.55), ey - size * math.sin(angle + 0.55))
    draw.polygon([(ex, ey), p1, p2], fill=pil_color(color))
    if label:
        f = pil_font(19, True)
        mx, my = (sx + ex) / 2, (sy + ey) / 2
        bbox = draw.textbbox((0, 0), label, font=f)
        draw.rounded_rectangle((mx - (bbox[2] - bbox[0]) / 2 - 8, my - 24, mx + (bbox[2] - bbox[0]) / 2 + 8, my + 8), radius=7, fill="white")
        draw.text((mx - (bbox[2] - bbox[0]) / 2, my - 20), label, font=f, fill=pil_color(color))


def diagram_devops(path: Path):
    img = Image.new("RGB", (1600, 900), "white")
    d = ImageDraw.Draw(img)
    title = pil_font(42, True)
    d.text((800, 45), "CHU TRÌNH DEVOPS", font=title, fill="#" + NAVY, anchor="ma")
    labels = ["Lập kế hoạch", "Viết mã", "Build", "Kiểm thử", "Phát hành", "Triển khai", "Vận hành", "Giám sát"]
    colors = [NAVY, BLUE, ORANGE, GREEN, NAVY, BLUE, ORANGE, GREEN]
    cx, cy, rx, ry = 800, 475, 570, 300
    points = []
    for i, label in enumerate(labels):
        a = -math.pi / 2 + i * 2 * math.pi / len(labels)
        x, y = cx + rx * math.cos(a), cy + ry * math.sin(a)
        points.append((x, y))
        rounded_box(d, (x - 125, y - 55, x + 125, y + 55), label, fill="#F8FAFC", outline=colors[i])
    for i in range(len(points)):
        p1, p2 = points[i], points[(i + 1) % len(points)]
        vx, vy = p2[0] - p1[0], p2[1] - p1[1]
        norm = max(1, math.hypot(vx, vy))
        start = (p1[0] + vx / norm * 135, p1[1] + vy / norm * 60)
        end = (p2[0] - vx / norm * 135, p2[1] - vy / norm * 60)
        arrow(d, start, end, colors[i], 4)
    d.text((800, 445), "Tự động hóa\nPhản hồi liên tục", font=pil_font(32, True), fill="#" + ORANGE, anchor="mm", align="center")
    img.save(path)


def diagram_system(path: Path):
    img = Image.new("RGB", (1600, 1000), "white")
    d = ImageDraw.Draw(img)
    d.text((800, 42), "KIẾN TRÚC ỨNG DỤNG PHÒNG ƠI", font=pil_font(42, True), fill="#" + NAVY, anchor="ma")
    rounded_box(d, (610, 105, 990, 220), "Người dùng", "Khách, sinh viên, chủ trọ và quản trị viên", LIGHT_BLUE, BLUE)
    rounded_box(d, (560, 280, 1040, 415), "Web container", "React 18, TypeScript, Vite build và Nginx reverse proxy", WHITE, ORANGE, ORANGE)
    rounded_box(d, (560, 490, 1040, 640), "API container", "FastAPI, JWT RBAC, SQLAlchemy, Alembic, AI và nghiệp vụ", WHITE, BLUE, NAVY)
    rounded_box(d, (85, 735, 390, 905), "PostgreSQL", "Dữ liệu giao dịch và cấu hình nguồn", PALE_BLUE, BLUE, NAVY)
    rounded_box(d, (455, 735, 760, 905), "Elasticsearch", "Full text và truy vấn địa lý", PALE_BLUE, BLUE, NAVY)
    rounded_box(d, (825, 735, 1130, 905), "Redis", "Broker cho tác vụ nền", PALE_BLUE, BLUE, NAVY)
    rounded_box(d, (1195, 735, 1500, 905), "Worker và Beat", "Celery, Scrapy và Playwright", PALE_BLUE, GREEN, GREEN)
    arrow(d, (800, 220), (800, 280), BLUE, label="HTTP")
    arrow(d, (800, 415), (800, 490), ORANGE, label="/api")
    arrow(d, (670, 640), (240, 735), BLUE)
    arrow(d, (750, 640), (605, 735), BLUE)
    arrow(d, (850, 640), (975, 735), BLUE)
    arrow(d, (930, 640), (1345, 735), GREEN)
    img.save(path)


def diagram_aws(path: Path):
    img = Image.new("RGB", (1600, 1000), "white")
    d = ImageDraw.Draw(img)
    d.text((800, 42), "KIẾN TRÚC TRIỂN KHAI ĐỀ XUẤT TRÊN AWS EC2", font=pil_font(40, True), fill="#" + NAVY, anchor="ma")
    rounded_box(d, (90, 180, 360, 330), "Internet", "Người dùng truy cập HTTP hoặc HTTPS", LIGHT_BLUE, BLUE)
    rounded_box(d, (455, 160, 760, 350), "Security Group", "Mở 80 và 443; SSH 22 chỉ từ IP quản trị", WHITE, ORANGE, ORANGE)
    d.rounded_rectangle((835, 105, 1515, 900), radius=28, fill="#F8FAFC", outline="#" + NAVY, width=5)
    d.text((1175, 128), "AWS EC2 Ubuntu Server", font=pil_font(31, True), fill="#" + NAVY, anchor="ma")
    rounded_box(d, (950, 205, 1400, 330), "Docker Compose", "Điều phối bảy service của hệ thống", WHITE, BLUE, NAVY)
    rounded_box(d, (900, 400, 1125, 555), "Web", "Nginx và React", WHITE, ORANGE, ORANGE)
    rounded_box(d, (1185, 400, 1410, 555), "API", "FastAPI và Uvicorn", WHITE, BLUE, NAVY)
    rounded_box(d, (875, 645, 1085, 805), "PostgreSQL", "Bind mount EBS", PALE_BLUE, BLUE, NAVY)
    rounded_box(d, (1120, 645, 1310, 805), "Redis", "Named volume", PALE_BLUE, BLUE, NAVY)
    rounded_box(d, (1340, 645, 1510, 805), "ES 8.15", "Elasticsearch\nNamed volume", PALE_BLUE, BLUE, NAVY)
    rounded_box(d, (450, 650, 735, 820), "GitHub Actions", "Test, build, SSH deploy và health check", WHITE, GREEN, GREEN)
    arrow(d, (360, 255), (455, 255), BLUE, label="80/443")
    arrow(d, (760, 255), (950, 260), ORANGE)
    arrow(d, (1060, 330), (1010, 400), BLUE)
    arrow(d, (1230, 330), (1295, 400), BLUE)
    arrow(d, (1295, 555), (980, 645), BLUE)
    arrow(d, (1295, 555), (1215, 645), BLUE)
    arrow(d, (1295, 555), (1425, 645), BLUE)
    arrow(d, (735, 735), (875, 735), GREEN, label="SSH")
    img.save(path)


def diagram_cicd(path: Path):
    img = Image.new("RGB", (1600, 850), "white")
    d = ImageDraw.Draw(img)
    d.text((800, 42), "PIPELINE CI CD ĐỀ XUẤT", font=pil_font(42, True), fill="#" + NAVY, anchor="ma")
    items = [
        ("Push / PR", "GitHub repository", NAVY),
        ("Backend CI", "Cài Python 3.11 và chạy pytest", BLUE),
        ("Frontend CI", "npm ci, test, typecheck và build", ORANGE),
        ("Đóng gói", "Kiểm tra Docker Compose và build image", GREEN),
        ("Triển khai", "SSH vào EC2 và docker compose up", NAVY),
        ("Xác minh", "Health check và rollback khi lỗi", GREEN),
    ]
    x_positions = [70, 320, 570, 820, 1070, 1320]
    for i, (title, body, color) in enumerate(items):
        rounded_box(d, (x_positions[i], 250, x_positions[i] + 210, 515), title, body, WHITE, color, color)
        if i < len(items) - 1:
            arrow(d, (x_positions[i] + 210, 382), (x_positions[i + 1], 382), color, 5)
    d.text((800, 650), "Điều kiện phát hành: toàn bộ kiểm tra bắt buộc đạt và secret chỉ lấy từ GitHub Environments", font=pil_font(27, True), fill="#" + GRAY, anchor="ma")
    img.save(path)


def diagram_services(path: Path):
    img = Image.new("RGB", (1600, 880), "white")
    d = ImageDraw.Draw(img)
    d.text((800, 45), "SƠ ĐỒ SERVICE TRONG DOCKER COMPOSE", font=pil_font(42, True), fill="#" + NAVY, anchor="ma")
    services = [
        ("web", "Nginx 1.27\nHost 8080 đến 80", ORANGE),
        ("api", "FastAPI\nHost 8000 đến 8000", BLUE),
        ("worker", "Celery worker\nKhông công bố port", GREEN),
        ("beat", "Celery beat\nLịch tác vụ", GREEN),
        ("postgres", "PostgreSQL 16\nBind mount data", NAVY),
        ("redis", "Redis 7\nNamed volume", NAVY),
        ("elasticsearch", "Elasticsearch 8.15.3\nNamed volume", NAVY),
    ]
    positions = [(100, 180), (500, 180), (900, 180), (1240, 180), (220, 580), (700, 580), (1160, 580)]
    for (title, body, color), (x, y) in zip(services, positions):
        rounded_box(d, (x, y, x + 280, y + 170), title, body, WHITE, color, color)
    arrow(d, (380, 265), (500, 265), ORANGE, label="/api")
    arrow(d, (640, 350), (360, 580), BLUE)
    arrow(d, (670, 350), (840, 580), BLUE)
    arrow(d, (700, 350), (1300, 580), BLUE)
    arrow(d, (1040, 350), (840, 580), GREEN)
    arrow(d, (1380, 350), (840, 580), GREEN)
    img.save(path)


def create_diagrams():
    ASSETS.mkdir(parents=True, exist_ok=True)
    builders = {
        "devops_cycle.png": diagram_devops,
        "system_architecture.png": diagram_system,
        "aws_architecture.png": diagram_aws,
        "cicd_pipeline.png": diagram_cicd,
        "compose_services.png": diagram_services,
    }
    for name, fn in builders.items():
        fn(ASSETS / name)


def set_run_font(run, name="Times New Roman", size=None, bold=None, italic=None, color=BLACK):
    run.font.name = name
    run._element.get_or_add_rPr().rFonts.set(qn("w:ascii"), name)
    run._element.get_or_add_rPr().rFonts.set(qn("w:hAnsi"), name)
    run._element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), name)
    if size is not None:
        run.font.size = Pt(size)
    if bold is not None:
        run.bold = bold
    if italic is not None:
        run.italic = italic
    run.font.color.rgb = RGBColor.from_string(color)


def set_cell_shading(cell, fill):
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = tc_pr.find(qn("w:shd"))
    if shd is None:
        shd = OxmlElement("w:shd")
        tc_pr.append(shd)
    shd.set(qn("w:fill"), fill)


def set_cell_margins(cell, top=100, start=110, bottom=100, end=110):
    tc = cell._tc
    tc_pr = tc.get_or_add_tcPr()
    tc_mar = tc_pr.first_child_found_in("w:tcMar")
    if tc_mar is None:
        tc_mar = OxmlElement("w:tcMar")
        tc_pr.append(tc_mar)
    for m, v in (("top", top), ("start", start), ("bottom", bottom), ("end", end)):
        node = tc_mar.find(qn(f"w:{m}"))
        if node is None:
            node = OxmlElement(f"w:{m}")
            tc_mar.append(node)
        node.set(qn("w:w"), str(v))
        node.set(qn("w:type"), "dxa")


def set_table_borders(table, color=LIGHT_GRAY, size="6"):
    tbl_pr = table._tbl.tblPr
    borders = tbl_pr.find(qn("w:tblBorders"))
    if borders is None:
        borders = OxmlElement("w:tblBorders")
        tbl_pr.append(borders)
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        tag = borders.find(qn(f"w:{edge}"))
        if tag is None:
            tag = OxmlElement(f"w:{edge}")
            borders.append(tag)
        tag.set(qn("w:val"), "single")
        tag.set(qn("w:sz"), size)
        tag.set(qn("w:color"), color)


def prevent_row_split(row):
    tr_pr = row._tr.get_or_add_trPr()
    cant_split = OxmlElement("w:cantSplit")
    tr_pr.append(cant_split)


def repeat_header(row):
    tr_pr = row._tr.get_or_add_trPr()
    tbl_header = OxmlElement("w:tblHeader")
    tbl_header.set(qn("w:val"), "true")
    tr_pr.append(tbl_header)


def add_field(paragraph, instr, placeholder=""):
    run = paragraph.add_run()
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    instr_text = OxmlElement("w:instrText")
    instr_text.set(qn("xml:space"), "preserve")
    instr_text.text = instr
    separate = OxmlElement("w:fldChar")
    separate.set(qn("w:fldCharType"), "separate")
    text = OxmlElement("w:t")
    text.text = placeholder
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    run._r.extend([begin, instr_text, separate, text, end])
    return run


def set_page_number_format(section, fmt="decimal", start=1):
    sect_pr = section._sectPr
    pg_num = sect_pr.find(qn("w:pgNumType"))
    if pg_num is None:
        pg_num = OxmlElement("w:pgNumType")
        sect_pr.append(pg_num)
    pg_num.set(qn("w:fmt"), fmt)
    pg_num.set(qn("w:start"), str(start))


def unlink_header_footer(section):
    section.header.is_linked_to_previous = False
    section.footer.is_linked_to_previous = False


def add_footer(section, roman=False):
    unlink_header_footer(section)
    footer = section.footer
    p = footer.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.clear()
    r = p.add_run("Trang ")
    set_run_font(r, size=10, color=BLACK)
    field = add_field(p, "PAGE", "1")
    set_run_font(field, size=10, color=BLACK)
    set_page_number_format(section, "lowerRoman" if roman else "decimal", 1)


def configure_styles(doc):
    normal = doc.styles["Normal"]
    normal.font.name = "Times New Roman"
    normal._element.rPr.rFonts.set(qn("w:ascii"), "Times New Roman")
    normal._element.rPr.rFonts.set(qn("w:hAnsi"), "Times New Roman")
    normal._element.rPr.rFonts.set(qn("w:eastAsia"), "Times New Roman")
    normal.font.size = Pt(12)
    pf = normal.paragraph_format
    pf.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    pf.line_spacing_rule = WD_LINE_SPACING.ONE_POINT_FIVE
    pf.space_after = Pt(6)
    pf.first_line_indent = Cm(1)

    title = doc.styles["Title"]
    title.font.name = "Times New Roman"
    title._element.rPr.rFonts.set(qn("w:ascii"), "Times New Roman")
    title._element.rPr.rFonts.set(qn("w:hAnsi"), "Times New Roman")
    title.font.size = Pt(19)
    title.font.bold = True
    title.font.color.rgb = RGBColor(0, 0, 0)
    title.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.CENTER
    title.paragraph_format.space_after = Pt(18)

    for name, size, before, after in (("Heading 1", 16, 16, 10), ("Heading 2", 14, 12, 6), ("Heading 3", 12.5, 9, 4)):
        style = doc.styles[name]
        style.font.name = "Times New Roman"
        style._element.rPr.rFonts.set(qn("w:ascii"), "Times New Roman")
        style._element.rPr.rFonts.set(qn("w:hAnsi"), "Times New Roman")
        style._element.rPr.rFonts.set(qn("w:eastAsia"), "Times New Roman")
        style.font.size = Pt(size)
        style.font.bold = True
        style.font.color.rgb = RGBColor(0, 0, 0)
        style.paragraph_format.space_before = Pt(before)
        style.paragraph_format.space_after = Pt(after)
        style.paragraph_format.keep_with_next = True
    doc.styles["Heading 1"].paragraph_format.alignment = WD_ALIGN_PARAGRAPH.CENTER
    doc.styles["Heading 1"].paragraph_format.page_break_before = True

    caption = doc.styles["Caption"]
    caption.font.name = "Times New Roman"
    caption._element.rPr.rFonts.set(qn("w:ascii"), "Times New Roman")
    caption._element.rPr.rFonts.set(qn("w:hAnsi"), "Times New Roman")
    caption.font.size = Pt(10.5)
    caption.font.italic = True
    caption.font.color.rgb = RGBColor.from_string(BLUE)
    caption.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.CENTER
    caption.paragraph_format.space_before = Pt(4)
    caption.paragraph_format.space_after = Pt(9)
    caption.paragraph_format.keep_together = True

    code = doc.styles.add_style("Code Block", WD_STYLE_TYPE.PARAGRAPH)
    code.font.name = "Consolas"
    code._element.rPr.rFonts.set(qn("w:ascii"), "Consolas")
    code._element.rPr.rFonts.set(qn("w:hAnsi"), "Consolas")
    code.font.size = Pt(8.5)
    code.paragraph_format.left_indent = Cm(0.45)
    code.paragraph_format.right_indent = Cm(0.25)
    code.paragraph_format.space_after = Pt(0)
    code.paragraph_format.line_spacing = 1.0


def add_body(doc, text, bold_lead=None):
    p = doc.add_paragraph()
    if bold_lead and text.startswith(bold_lead):
        r = p.add_run(bold_lead)
        set_run_font(r, bold=True)
        r = p.add_run(text[len(bold_lead):])
        set_run_font(r)
    else:
        r = p.add_run(text)
        set_run_font(r)
    p.paragraph_format.keep_together = True
    return p


def add_bullets(doc, items):
    for item in items:
        p = doc.add_paragraph(style="List Bullet")
        p.paragraph_format.left_indent = Cm(0.75)
        p.paragraph_format.first_line_indent = Cm(-0.35)
        p.paragraph_format.space_after = Pt(3)
        p.paragraph_format.line_spacing = 1.25
        set_run_font(p.add_run(item), size=11.5)


def add_numbered(doc, items):
    for index, item in enumerate(items, start=1):
        p = doc.add_paragraph()
        p.paragraph_format.left_indent = Cm(0.75)
        p.paragraph_format.first_line_indent = Cm(-0.35)
        p.paragraph_format.space_after = Pt(4)
        p.paragraph_format.line_spacing = 1.25
        set_run_font(p.add_run(f"{index}. {item}"), size=11.5)


def add_code(doc, code):
    lines = code.strip("\n").splitlines()
    for i, line in enumerate(lines):
        p = doc.add_paragraph(style="Code Block")
        p.paragraph_format.keep_with_next = i < len(lines) - 1
        set_cell = p._p.get_or_add_pPr()
        shd = OxmlElement("w:shd")
        shd.set(qn("w:fill"), "F3F4F6")
        set_cell.append(shd)
        r = p.add_run(line if line else " ")
        set_run_font(r, name="Consolas", size=8.5, color="1F2937")


def add_table(doc, headers, rows, widths=None, font_size=9.5):
    table = doc.add_table(rows=1, cols=len(headers))
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    set_table_borders(table)
    hdr = table.rows[0]
    repeat_header(hdr)
    prevent_row_split(hdr)
    for idx, text in enumerate(headers):
        cell = hdr.cells[idx]
        set_cell_shading(cell, NAVY)
        set_cell_margins(cell)
        cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
        p = cell.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        set_run_font(p.add_run(str(text)), size=font_size, bold=True, color=WHITE)
    for r_idx, row in enumerate(rows):
        cells = table.add_row().cells
        prevent_row_split(table.rows[-1])
        for c_idx, value in enumerate(row):
            cell = cells[c_idx]
            set_cell_margins(cell)
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            if r_idx % 2:
                set_cell_shading(cell, PALE_BLUE)
            p = cell.paragraphs[0]
            p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.line_spacing = 1.12
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER if c_idx == 0 and len(str(value)) < 30 else WD_ALIGN_PARAGRAPH.LEFT
            set_run_font(p.add_run(str(value)), size=font_size)
    if widths:
        for row in table.rows:
            for idx, width in enumerate(widths):
                row.cells[idx].width = Inches(width)
    doc.add_paragraph().paragraph_format.space_after = Pt(2)
    return table


def add_caption(doc, title):
    p = doc.add_paragraph(style="Caption")
    r = p.add_run("Hình ")
    set_run_font(r, size=10.5, italic=True, color=BLUE)
    field = add_field(p, "SEQ Hình \\* ARABIC", "1")
    set_run_font(field, size=10.5, italic=True, color=BLUE)
    r = p.add_run(" " + title)
    set_run_font(r, size=10.5, italic=True, color=BLUE)
    return p


def add_figure(doc, path, title, width=6.15):
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.keep_with_next = True
    p.paragraph_format.space_after = Pt(0)
    p.add_run().add_picture(str(path), width=Inches(width))
    add_caption(doc, title)


def heading(doc, text, level):
    p = doc.add_paragraph(text, style=f"Heading {level}")
    for r in p.runs:
        set_run_font(r, size={1: 16, 2: 14, 3: 12.5}[level], bold=True)
    return p


def add_header(section, text="BÁO CÁO TRIỂN KHAI DEVOPS HỆ THỐNG PHÒNG ƠI"):
    section.header.is_linked_to_previous = False
    p = section.header.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    p.clear()
    set_run_font(p.add_run(text), size=9, color=GRAY)


def add_toc(doc):
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    set_run_font(p.add_run("MỤC LỤC"), size=16, bold=True)
    p = doc.add_paragraph()
    add_field(p, 'TOC \\o "1-3" \\h \\z \\u', "Mục lục sẽ được cập nhật khi mở bằng Microsoft Word")


def add_list_of_figures(doc):
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    set_run_font(p.add_run("DANH MỤC HÌNH ẢNH"), size=16, bold=True)
    p = doc.add_paragraph()
    add_field(p, 'TOC \\h \\z \\c "Hình"', "Danh mục hình sẽ được cập nhật khi mở bằng Microsoft Word")


def build():
    create_diagrams()
    doc = Document()
    configure_styles(doc)
    sec0 = doc.sections[0]
    sec0.top_margin = Cm(2.1)
    sec0.bottom_margin = Cm(2.0)
    sec0.left_margin = Cm(2.5)
    sec0.right_margin = Cm(2.0)
    sec0.different_first_page_header_footer = True

    # Trang bìa
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    set_run_font(p.add_run("TRƯỜNG ĐẠI HỌC ĐÔNG Á"), size=16, bold=True)
    p.paragraph_format.space_after = Pt(28)
    logo = ROOT / "frontend" / "public" / "brand" / "logo-full.png"
    if logo.exists():
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.add_run().add_picture(str(logo), width=Inches(2.6))
        p.paragraph_format.space_after = Pt(24)
    title = doc.add_paragraph(style="Title")
    title.add_run("BÁO CÁO TRIỂN KHAI HỆ THỐNG PHÒNG ƠI VỚI DOCKER VÀ DEVOPS")
    subtitle = doc.add_paragraph()
    subtitle.alignment = WD_ALIGN_PARAGRAPH.CENTER
    subtitle.paragraph_format.space_after = Pt(24)
    set_run_font(subtitle.add_run("Định hướng triển khai trên Ubuntu Server và AWS EC2"), size=14, bold=True)
    add_table(doc, ["Thành viên", "Lớp"], [
        ("Đặng Công Vũ", "ST23D"),
        ("Lương Chí Bảo", "ST23D"),
        ("Nguyễn Đình Nhàng", "ST23D"),
        ("Phan Trần Xuân Huy", "ST23D"),
    ], widths=[4.7, 1.5], font_size=11)
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(26)
    set_run_font(p.add_run("Đà Nẵng 2026"), size=13, bold=True)

    # Phần đầu, đánh số La Mã
    sec1 = doc.add_section(WD_SECTION.NEW_PAGE)
    sec1.top_margin = Cm(2.0)
    sec1.bottom_margin = Cm(1.8)
    sec1.left_margin = Cm(2.5)
    sec1.right_margin = Cm(2.0)
    add_header(sec1)
    add_footer(sec1, roman=True)
    add_toc(doc)
    doc.add_page_break()
    add_list_of_figures(doc)
    doc.add_page_break()
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    set_run_font(p.add_run("LỜI MỞ ĐẦU"), size=16, bold=True)
    add_body(doc, "Phòng Ơi là hệ thống web nhiều dịch vụ dùng React, FastAPI, PostgreSQL, Elasticsearch, Redis, Celery, Scrapy và Playwright. Khi số thành phần tăng, cách cài trực tiếp từng dịch vụ trên một máy khó lặp lại và khó kiểm soát phiên bản. Docker giải quyết vấn đề đóng gói; Docker Compose mô tả quan hệ giữa các dịch vụ; Nginx cung cấp một điểm truy cập thống nhất; còn quy trình DevOps giúp kiểm tra và triển khai thay đổi có kiểm soát.")
    add_body(doc, "Báo cáo này đối chiếu trực tiếp với mã nguồn hiện tại ngày 15 tháng 11 năm 2026. Phần Docker Compose, Dockerfile, Nginx, kiểm thử và build được đánh giá từ codebase và lệnh chạy thực tế. Phần AWS EC2 cùng GitHub Actions trình bày kiến trúc và quy trình triển khai đề xuất; repository chưa có workflow CI/CD và môi trường kiểm tra không có bằng chứng một EC2 production đang hoạt động. Cách phân biệt này giúp kết quả không vượt quá dữ liệu có thể kiểm chứng.")

    # Thân báo cáo, đánh số Ả Rập từ 1
    sec2 = doc.add_section(WD_SECTION.NEW_PAGE)
    sec2.top_margin = Cm(2.0)
    sec2.bottom_margin = Cm(1.8)
    sec2.left_margin = Cm(2.5)
    sec2.right_margin = Cm(2.0)
    add_header(sec2)
    add_footer(sec2, roman=False)

    heading(doc, "CHƯƠNG 1 CƠ SỞ LÝ THUYẾT", 1)
    heading(doc, "1.1 Tổng quan về DevOps", 2)
    add_body(doc, "DevOps là cách tổ chức quy trình phát triển và vận hành theo một vòng phản hồi liên tục. Thay vì chờ đến cuối dự án mới đóng gói và triển khai, nhóm kiểm tra mã nguồn, build, test, phát hành, triển khai và giám sát theo từng thay đổi nhỏ. Giá trị chính của DevOps không nằm ở một công cụ riêng lẻ mà ở việc các bước có thể lặp lại, đo được và truy vết đến commit cụ thể.")
    add_body(doc, "Với Phòng Ơi, DevOps cần giải quyết ba nhóm việc: tái tạo cùng một môi trường cho bảy service, kiểm tra đồng thời backend và frontend, và cập nhật máy chủ mà không làm mất PostgreSQL, uploads hoặc cookie vận hành. Docker, Compose, GitHub và quy trình health check tạo thành nền tảng cho ba nhóm việc này.")
    add_figure(doc, ASSETS / "devops_cycle.png", "Chu trình DevOps áp dụng cho hệ thống Phòng Ơi", width=6.0)

    heading(doc, "1.2 Linux và Ubuntu Server trong DevOps", 2)
    add_body(doc, "Linux là nền tảng phổ biến cho máy chủ container vì hỗ trợ tốt namespace, control group, mạng và hệ thống tệp mà Docker sử dụng. Ubuntu Server phù hợp cho đồ án nhờ hệ sinh thái gói rộng, tài liệu rõ và khả năng chạy trên máy ảo cục bộ hoặc EC2. Trong kiến trúc đề xuất, Ubuntu Server là hệ điều hành host; ứng dụng và phụ thuộc được đặt trong container để giảm chênh lệch giữa máy phát triển và máy chủ.")
    add_table(doc, ["Thành phần host", "Mục đích", "Yêu cầu vận hành"], [
        ("Ubuntu Server 22.04 hoặc 24.04 LTS", "Hệ điều hành cho EC2", "Cập nhật bảo mật định kỳ"),
        ("OpenSSH hoặc EC2 Instance Connect", "Quản trị từ xa", "Giới hạn nguồn truy cập cổng 22"),
        ("Docker Engine", "Chạy container", "Dùng repository chính thức và service systemd"),
        ("Docker Compose plugin", "Điều phối service", "Kiểm tra cấu hình trước khi up"),
        ("EBS hoặc storage bền vững", "Lưu PostgreSQL và uploads", "Sao lưu và giám sát dung lượng"),
    ], widths=[2.0, 2.3, 2.2])

    heading(doc, "1.3 Docker và Containerization", 2)
    add_body(doc, "Container đóng gói ứng dụng cùng thư viện và lệnh khởi động, nhưng dùng chung kernel của host. Image là mẫu bất biến; container là tiến trình được tạo từ image; volume hoặc bind mount giữ dữ liệu ngoài vòng đời container. Phòng Ơi dùng image tự build cho API và web, đồng thời dùng image chính thức cho PostgreSQL, Redis và Elasticsearch.")
    add_body(doc, "Backend image bắt đầu từ Python 3.11 slim, cài requirements, bổ sung Chromium cho Playwright, sao chép Alembic, mã nguồn và mô hình ML. Frontend dùng multi-stage build: Node 22 tạo thư mục dist, sau đó Nginx 1.27 chỉ nhận các tệp đã build. Cách này không đưa Node và source frontend vào image runtime.")

    heading(doc, "1.4 Docker Compose", 2)
    add_body(doc, "Docker Compose dùng một tệp YAML để mô tả service, image, build context, biến môi trường, volume, port, health check và quan hệ phụ thuộc. Compose tạo mạng mặc định, vì vậy các container gọi nhau bằng tên service như postgres, redis, elasticsearch và api thay vì IP cố định. Tệp hiện tại mô tả bảy service: postgres, redis, elasticsearch, api, worker, beat và web.")
    add_table(doc, ["Service", "Image hoặc build", "Port công bố", "Dữ liệu bền vững"], [
        ("web", "Build frontend, runtime Nginx", "8080 đến 80", "Không"),
        ("api", "Build backend", "8000 đến 8000", "uploads và cookies"),
        ("worker", "Dùng chung image backend", "Không", "Dùng chung uploads/cookies"),
        ("beat", "Dùng chung image backend", "Không", "Lịch Celery tạm thời"),
        ("postgres", "postgres:16-alpine", "Không", "./data/pgdata"),
        ("redis", "redis:7-alpine", "Không", "redisdata"),
        ("elasticsearch", "elasticsearch:8.15.3", "Không", "esdata"),
    ], widths=[1.05, 2.2, 1.3, 2.0], font_size=8.8)
    add_figure(doc, ASSETS / "compose_services.png", "Cấu trúc service trong Docker Compose", width=6.15)

    heading(doc, "1.5 Web Server và Reverse Proxy Nginx", 2)
    add_body(doc, "Nginx trong container web phục vụ React SPA và chuyển tiếp hai nhóm request. Đường dẫn /api được proxy sang service api cổng 8000; /uploads cũng đi qua API; các đường dẫn còn lại dùng try_files để trả index.html cho React Router. Cấu hình resolver 127.0.0.11 cho phép Nginx tra lại tên api qua DNS nội bộ khi container được tạo lại và đổi IP.")
    add_code(doc, """location /api/ { proxy_pass $api; proxy_set_header Host $host; }
location /uploads/ { proxy_pass $api; }
location / { try_files $uri /index.html; }""")

    heading(doc, "1.6 AWS EC2 và hạ tầng đám mây cơ bản", 2)
    add_body(doc, "Amazon EC2 cung cấp máy chủ ảo trong một VPC. Một triển khai tối thiểu cần AMI, loại instance, key pair hoặc EC2 Instance Connect, security group, địa chỉ IP và EBS. Security group hoạt động như firewall ở cấp instance. Cổng 80 và 443 có thể mở cho người dùng; cổng 22 chỉ nên cho phép từ IP quản trị hoặc thay bằng phương thức kết nối quản trị không công bố SSH ra toàn Internet.")
    add_table(doc, ["Cổng", "Nguồn đề xuất", "Mục đích"], [
        ("22 TCP", "IP quản trị hoặc EC2 Instance Connect", "SSH quản trị"),
        ("80 TCP", "0.0.0.0/0 và ::/0", "HTTP và chuyển hướng sang HTTPS"),
        ("443 TCP", "0.0.0.0/0 và ::/0", "HTTPS cho người dùng"),
        ("8000 TCP", "Không công bố Internet", "API chỉ qua Nginx"),
        ("5432, 6379, 9200", "Không công bố Internet", "Database, Redis và Elasticsearch nội bộ"),
    ], widths=[1.1, 2.7, 2.6])

    heading(doc, "1.7 CI CD và GitHub Actions", 2)
    add_body(doc, "Continuous Integration chạy kiểm tra tự động khi push hoặc mở pull request. Continuous Delivery hoặc Deployment bổ sung bước đóng gói và đưa phiên bản đã kiểm tra tới môi trường đích. GitHub Actions lưu workflow trong .github/workflows; secret triển khai phải đặt trong GitHub Environments hoặc repository secrets, không ghi trực tiếp trong YAML.")
    add_figure(doc, ASSETS / "cicd_pipeline.png", "Pipeline CI CD đề xuất cho repository", width=6.15)

    heading(doc, "CHƯƠNG 2 PHÂN TÍCH VÀ THIẾT KẾ HỆ THỐNG", 1)
    heading(doc, "2.1 Mục tiêu của đồ án", 2)
    add_body(doc, "Mục tiêu triển khai là đưa Phòng Ơi từ codebase nhiều thành phần thành một hệ thống có thể cài lại bằng lệnh nhất quán, giữ dữ liệu khi container thay đổi, kiểm tra được trước khi phát hành và có đường nâng cấp lên máy chủ đám mây. Kiến trúc phải phục vụ 85 route API, 102 profile nguồn và ba nhóm giao diện sinh viên, chủ trọ, quản trị viên.")
    add_bullets(doc, [
        "Đóng gói frontend và backend bằng Dockerfile có phiên bản runtime rõ ràng.",
        "Điều phối web, API, worker, scheduler, database, search và Redis bằng Docker Compose.",
        "Chỉ công bố web và API cần thiết; giữ dịch vụ dữ liệu trong mạng container.",
        "Tách secret và dữ liệu bền vững khỏi image và Git.",
        "Chuẩn bị quy trình CI/CD có kiểm thử, health check và rollback.",
    ])

    heading(doc, "2.2 Bài toán cần giải quyết", 2)
    add_table(doc, ["Vấn đề", "Ảnh hưởng", "Giải pháp thiết kế"], [
        ("Nhiều phiên bản runtime", "Máy khác nhau dễ chạy sai", "Khóa phiên bản trong Dockerfile và lockfile"),
        ("Bảy dịch vụ phụ thuộc", "Khởi động sai thứ tự", "Health check và depends_on theo điều kiện"),
        ("Tác vụ crawl dài", "Chặn request web", "Tách Celery worker và beat"),
        ("Dữ liệu cần giữ", "Mất dữ liệu khi tạo lại container", "Bind mount PostgreSQL/uploads và named volume"),
        ("Secret nhạy cảm", "Rủi ro lộ JWT, ingest token và cookie", "Env file ngoài Git và GitHub Environment secrets"),
        ("Nguồn ngoài thay đổi", "Crawler partial hoặc error", "Health score, selector riêng và tự tạm dừng"),
    ], widths=[1.6, 2.1, 2.8], font_size=9)

    heading(doc, "2.3 Phân tích yêu cầu hệ thống", 2)
    add_table(doc, ["Mã", "Yêu cầu triển khai", "Tiêu chí chấp nhận"], [
        ("DV01", "Build web và API từ mã nguồn", "Image tạo thành công và không chứa secret"),
        ("DV02", "Khởi động đồng bộ", "docker compose up tạo đủ bảy service"),
        ("DV03", "Sẵn sàng theo phụ thuộc", "API chỉ bắt đầu sau database, Redis và Elasticsearch healthy"),
        ("DV04", "Lưu dữ liệu", "Tạo lại container không xóa PostgreSQL và uploads"),
        ("DV05", "Reverse proxy", "Web phục vụ SPA, /api và /uploads đúng backend"),
        ("DV06", "Migration", "API chạy Alembic upgrade head trước Uvicorn"),
        ("DV07", "Bảo mật production", "Secret tối thiểu 32 ký tự và JWT khác ingest token"),
        ("DV08", "Kiểm thử CI", "Backend, frontend, typecheck và build có job riêng"),
        ("DV09", "Triển khai EC2", "Chỉ phiên bản đạt CI được deploy và health check"),
        ("DV10", "Khôi phục", "Có tag/commit cũ và lệnh rollback được ghi nhận"),
    ], widths=[0.75, 2.9, 2.9], font_size=8.8)

    heading(doc, "2.4 Kiến trúc tổng quan của hệ thống", 2)
    add_body(doc, "React không kết nối trực tiếp PostgreSQL, Elasticsearch, Redis hay LLM. Mọi nghiệp vụ đi qua FastAPI để áp dụng schema, xác thực và phân quyền. API ghi dữ liệu giao dịch vào PostgreSQL, dùng Elasticsearch cho full text/geo khi sẵn sàng và đưa tác vụ dài qua Redis tới Celery. Worker gọi crawler, connector và pipeline; beat phát lịch định kỳ.")
    add_figure(doc, ASSETS / "system_architecture.png", "Kiến trúc ứng dụng và luồng giao tiếp giữa các service", width=6.15)

    heading(doc, "2.5 Sơ đồ kiến trúc triển khai trên AWS EC2", 2)
    add_body(doc, "Phương án phù hợp với giai đoạn đồ án là single-host Compose trên một EC2 Ubuntu Server có EBS đủ dung lượng. Nginx là điểm vào duy nhất. API, worker, beat, PostgreSQL, Redis và Elasticsearch chỉ tham gia mạng Compose. Khi tải tăng hoặc yêu cầu sẵn sàng cao hơn, database và search nên tách sang dịch vụ quản lý; phương án này được trình bày ở Chương 5.")
    add_figure(doc, ASSETS / "aws_architecture.png", "Kiến trúc triển khai đề xuất trên một máy AWS EC2", width=6.15)

    heading(doc, "CHƯƠNG 3 TRIỂN KHAI HỆ THỐNG VỚI DOCKER VÀ DEVOPS", 1)
    heading(doc, "3.1 Công nghệ và công cụ sử dụng", 2)
    add_table(doc, ["Nhóm", "Công nghệ", "Phiên bản hoặc trạng thái"], [
        ("Frontend", "React, TypeScript, Vite, Tailwind", "React 18.3.1, TypeScript 5.6.3, Vite 7.3.7"),
        ("Web server", "Nginx", "1.27 Alpine trong image runtime"),
        ("Backend", "Python, FastAPI, Uvicorn", "Python 3.11, FastAPI 0.115.6"),
        ("ORM và migration", "SQLAlchemy, Alembic", "2.0.36 và 1.14.0"),
        ("Dữ liệu", "PostgreSQL, Elasticsearch, Redis", "16, 8.15.3 và 7"),
        ("Tác vụ nền", "Celery", "5.4.0"),
        ("Crawler", "Scrapy và Playwright", "Scrapy 2.19.0, scrapy-playwright 0.0.48"),
        ("Đóng gói", "Docker và Compose", "Client 29.8.2, Compose 5.6.0 tại máy kiểm tra"),
        ("Cloud", "AWS EC2 Ubuntu Server", "Thiết kế đề xuất, chưa có bằng chứng EC2 chạy"),
        ("CI CD", "GitHub Actions", "Thiết kế đề xuất, repository chưa có workflow"),
    ], widths=[1.35, 2.5, 2.55], font_size=8.6)

    heading(doc, "3.2 Cấu hình hạ tầng đám mây AWS EC2", 2)
    add_numbered(doc, [
        "Tạo EC2 dùng Ubuntu Server LTS trong VPC và subnet có đường ra Internet phù hợp.",
        "Chọn dung lượng CPU/RAM đủ cho Elasticsearch; với đồ án nên bắt đầu từ 4 vCPU và 8 GB RAM nếu chạy toàn bộ bảy service trên cùng máy.",
        "Gắn EBS và thiết lập cảnh báo dung lượng; PostgreSQL cùng uploads phải nằm trên storage bền vững.",
        "Tạo security group chỉ mở 80 và 443 công khai; cổng 22 giới hạn theo IP quản trị hoặc dùng EC2 Instance Connect.",
        "Gắn Elastic IP hoặc DNS; cài chứng chỉ TLS ở reverse proxy trước khi công bố Internet.",
    ])
    add_body(doc, "Kích thước instance nêu trên là điểm khởi đầu cho thử nghiệm, không phải cấu hình bảo đảm production. Cần đo CPU, RAM, IOPS, dung lượng Elasticsearch và số tác vụ Playwright thực tế trước khi chọn loại instance cuối cùng.")

    heading(doc, "3.3 Kết nối và cài đặt môi trường máy chủ", 2)
    add_code(doc, """# Kết nối SSH bằng key pair
chmod 400 phongoi-ec2.pem
ssh -i phongoi-ec2.pem ubuntu@<PUBLIC_DNS_OR_IP>

# Cập nhật hệ điều hành
sudo apt update && sudo apt upgrade -y

# Cài Docker Engine theo repository chính thức của Docker
# Sau khi cài, kiểm tra:
docker --version
docker compose version

# Cho phép user hiện tại dùng Docker
sudo usermod -aG docker $USER
newgrp docker""")
    add_body(doc, "Private key chỉ lưu trên máy quản trị hoặc secret store. Không đưa tệp pem, .env, cookie Facebook, database hoặc uploads vào repository. Trước khi triển khai, tạo .env.docker và backend/.env trực tiếp trên máy chủ với quyền đọc hạn chế.")

    heading(doc, "3.4 Xây dựng Docker Image cho các dịch vụ", 2)
    add_body(doc, "Image backend dùng một stage vì cần Python, Chromium và mô hình ML ở runtime. Lệnh CMD chạy kiểm tra Alembic cho database cũ, nâng schema lên head rồi mới khởi động Uvicorn. Image frontend dùng hai stage; npm ci bảo đảm cài theo package-lock, npm run build sinh tài nguyên tĩnh và Nginx phục vụ kết quả.")
    add_code(doc, """# Kiểm tra cấu hình trước khi build
docker compose config --quiet

# Build hai image tự quản lý
docker compose build api web

# Liệt kê image
docker compose images""")
    add_table(doc, ["Image", "Nội dung runtime", "Điểm cần kiểm tra"], [
        ("phongoi api", "Python 3.11, FastAPI, Chromium, Alembic, models", "Kích thước image và bản vá Chromium"),
        ("phongoi web", "Nginx và thư mục dist", "Không còn source Node trong runtime"),
        ("postgres", "PostgreSQL 16 Alpine", "Bind mount và backup"),
        ("redis", "Redis 7 Alpine", "AOF và dung lượng volume"),
        ("elasticsearch", "Elasticsearch 8.15.3", "Heap 512 MB và dung lượng index"),
    ], widths=[1.35, 2.65, 2.45], font_size=9)

    heading(doc, "3.5 Cấu hình Reverse Proxy với Nginx", 2)
    add_body(doc, "Nginx hiện nằm trong container web và công bố cổng 8080 ở môi trường Compose. Trên EC2 công khai, nên ánh xạ 80 và bổ sung TLS ở Nginx host, load balancer hoặc container chuyên trách. client_max_body_size 60m phải đồng bộ với giới hạn upload backend. Header X-Forwarded-For và X-Forwarded-Proto nên được bổ sung khi dùng HTTPS hoặc nhiều lớp proxy.")
    add_code(doc, """location /api/ {
    proxy_pass http://api:8000;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
}""")

    heading(doc, "3.6 Dàn xếp hệ thống với Docker Compose", 2)
    add_body(doc, "Compose dùng health check để ngăn API khởi động trước PostgreSQL, Redis và Elasticsearch. Worker và beat tiếp tục phụ thuộc API healthy. PostgreSQL ghi xuống ./data/pgdata; uploads và cookie được bind mount; Redis và Elasticsearch dùng named volume. Cách phân tách này giúp tạo lại container mà không xóa dữ liệu, với điều kiện không chạy down -v hoặc xóa thư mục data.")
    add_code(doc, """services:
  api:
    depends_on:
      postgres:
        condition: service_healthy
      redis:
        condition: service_healthy
      elasticsearch:
        condition: service_healthy
    restart: unless-stopped""")

    heading(doc, "3.7 Khởi chạy hệ thống", 2)
    add_code(doc, """git clone https://github.com/devvd25/phongoi.git
cd phongoi
cp .env.docker.example .env.docker
cp backend/.env.example backend/.env
# Điền secret production và cấu hình dịch vụ ngoài

docker compose config --quiet
docker compose up -d --build
docker compose ps
docker compose logs --tail=100 api web worker beat

# Xác minh
curl -f http://127.0.0.1:8000/api/health
curl -I http://127.0.0.1:8080""")
    add_body(doc, "Không chạy python -m app.seed trên database thật vì module seed xóa và tạo lại schema trước khi sinh dữ liệu mẫu. Database production phải được nâng cấp bằng Alembic và tài khoản quản trị phải được khởi tạo theo quy trình riêng.")

    heading(doc, "3.8 Quy trình cập nhật thủ công", 2)
    add_numbered(doc, [
        "Ghi nhận commit đang chạy và sao lưu PostgreSQL cùng uploads.",
        "Kéo branch hoặc tag đã được kiểm thử; không triển khai trực tiếp working tree chưa commit.",
        "Chạy docker compose config --quiet, backend test, frontend typecheck và build.",
        "Build image mới rồi chạy docker compose up -d; Compose chỉ tạo lại service thay đổi.",
        "Theo dõi docker compose ps, logs và /api/health; kiểm tra trang web qua Nginx.",
        "Nếu health check thất bại, checkout tag/commit trước, build lại và khôi phục database khi migration không tương thích ngược.",
    ])
    add_code(doc, """git fetch --all --tags
git checkout <release-tag>
docker compose config --quiet
docker compose up -d --build
docker compose ps
curl -f http://127.0.0.1:8000/api/health""")

    heading(doc, "CHƯƠNG 4 KẾT QUẢ THỰC NGHIỆM VÀ ĐÁNH GIÁ", 1)
    heading(doc, "4.1 Giao diện Frontend sau khi triển khai", 2)
    add_body(doc, "Frontend đã build thành công bằng Vite trong môi trường kiểm tra ngày 15 tháng 11 năm 2026. Build xử lý 2.662 module và sinh các chunk cho trang công khai, sinh viên, chủ trọ và các màn hình quản trị mới. Ảnh dưới đây là giao diện quản trị nguồn thu thập từ lần kiểm thử giao diện cục bộ, không phải bằng chứng một địa chỉ AWS công khai.")
    screenshot = ROOT / "artifacts" / "sources-rental-portals.png"
    if screenshot.exists():
        add_figure(doc, screenshot, "Giao diện quản trị nguồn thu thập trong môi trường kiểm thử", width=5.8)
    add_table(doc, ["Kiểm tra frontend", "Kết quả", "Đánh giá"], [
        ("npm run typecheck", "Đạt", "Không có lỗi TypeScript"),
        ("npm run build", "Đạt", "Vite build 2.662 module"),
        ("npm test", "9 đạt, 4 không đạt", "Còn lỗi test admin do trạng thái auth và truy vấn phần tử"),
    ], widths=[1.8, 1.55, 3.2])

    heading(doc, "4.2 Trạng thái container sau khi build và chạy", 2)
    add_body(doc, "Tệp Docker Compose đã được kiểm tra bằng docker compose config --quiet và hợp lệ. Docker client 29.8.2 cùng Compose 5.6.0 có trên máy kiểm tra. Tuy nhiên Docker Desktop Linux Engine không chạy tại thời điểm đo, nên docker compose ps không thể kết nối daemon và không có bằng chứng container đang Up hoặc Healthy. Báo cáo không chuyển trạng thái này thành kết quả triển khai thành công.")
    add_table(doc, ["Hạng mục", "Kết quả quan sát", "Trạng thái"], [
        ("Compose syntax", "docker compose config --quiet không báo lỗi", "Đạt"),
        ("Danh sách service", "postgres, redis, elasticsearch, api, worker, beat, web", "Đủ 7 service"),
        ("Docker client", "29.8.2", "Có"),
        ("Docker Compose", "5.6.0", "Có"),
        ("Docker daemon", "Không tìm thấy Docker Desktop Linux Engine pipe", "Chưa chạy"),
        ("Container ps", "Không lấy được trạng thái runtime", "Chưa xác minh"),
    ], widths=[1.5, 3.2, 1.7], font_size=9)

    heading(doc, "4.3 Kết quả chạy CI CD bằng GitHub Actions", 2)
    add_body(doc, "Repository tại commit gần nhất dc55d32 chưa có thư mục .github/workflows. Vì vậy chưa có run GitHub Actions để chứng minh CI hoặc CD đã thực thi. Các lệnh kiểm tra được chạy trực tiếp trong workspace, cho kết quả backend 116 test đạt; frontend 9 test đạt và 4 test không đạt; TypeScript và production build đạt.")
    add_table(doc, ["Bước pipeline", "Kết quả hiện tại", "Điều kiện trước khi bật CD"], [
        ("Backend pytest", "116 đạt, 1 cảnh báo deprecation", "Có thể đưa vào job bắt buộc"),
        ("Frontend Vitest", "9 đạt, 4 không đạt", "Sửa test isolation/auth trước khi khóa branch"),
        ("TypeScript", "Đạt", "Có thể đưa vào job bắt buộc"),
        ("Vite production build", "Đạt, 2.662 module", "Có thể đưa vào job bắt buộc"),
        ("Docker Compose config", "Đạt", "Thêm build image trên runner"),
        ("Deploy EC2", "Chưa có workflow và secret", "Tạo environment, approval và health check"),
    ], widths=[1.75, 2.1, 2.55], font_size=9)
    add_body(doc, "Workflow đề xuất chỉ chạy deploy khi bốn nhóm kiểm tra bắt buộc đạt. Với trạng thái frontend hiện tại, job deploy phải dừng. Cách này biến lỗi test thành tín hiệu chặn phát hành thay vì bỏ qua để lấy một kết quả CI màu xanh không phản ánh chất lượng thực tế.")

    heading(doc, "4.4 Đánh giá tổng kết", 2)
    add_table(doc, ["Tiêu chí", "Mức đáp ứng", "Nhận xét"], [
        ("Đóng gói ứng dụng", "Tốt", "Có Dockerfile backend và multi-stage frontend"),
        ("Điều phối dịch vụ", "Tốt", "Bảy service, health check và phụ thuộc rõ"),
        ("Dữ liệu bền vững", "Khá", "Có volume/bind mount; cần backup tự động"),
        ("Bảo mật mạng", "Khá", "Dịch vụ dữ liệu không công bố port; cần TLS và secret manager"),
        ("Kiểm thử backend", "Tốt", "116 test đạt trong lần chạy hiện tại"),
        ("Kiểm thử frontend", "Chưa đạt cổng phát hành", "Còn 4 test không đạt"),
        ("CI CD", "Chưa triển khai", "Không có workflow GitHub Actions"),
        ("AWS EC2", "Chưa xác minh", "Có kiến trúc và lệnh đề xuất, chưa có runtime evidence"),
        ("Quan sát hệ thống", "Cơ bản", "Có health endpoint và log; chưa có metrics/alert tập trung"),
    ], widths=[1.7, 1.65, 3.05], font_size=9)

    heading(doc, "CHƯƠNG 5 KẾT LUẬN VÀ HƯỚNG PHÁT TRIỂN", 1)
    heading(doc, "5.1 Kết luận", 2)
    add_body(doc, "Codebase Phòng Ơi đã có nền tảng container hóa phù hợp cho một triển khai single-host: hai Dockerfile, bảy service Compose, health check, Alembic, Nginx reverse proxy và lưu dữ liệu ngoài container. Backend test và frontend build cho thấy phần lớn chuỗi kiểm tra có thể tự động hóa ngay. Hệ thống chưa thể được kết luận đã triển khai production trên AWS vì không có Docker runtime đang chạy, không có bằng chứng EC2 và repository chưa có GitHub Actions.")
    add_body(doc, "Bước tiếp theo hợp lý là hoàn tất bốn frontend test, tạo workflow CI chỉ kiểm tra, sau đó mới mở job CD tới một EC2 thử nghiệm. Khi đó báo cáo có thể bổ sung ảnh EC2, output docker compose ps, URL HTTPS, thời gian triển khai và lịch sử GitHub Actions thực tế.")

    heading(doc, "5.2 Hạn chế", 2)
    add_bullets(doc, [
        "Kiến trúc single-host tạo điểm lỗi duy nhất; database và search chia sẻ tài nguyên với crawler Playwright.",
        "PostgreSQL bind mount vào thư mục host nhưng chưa có lịch backup, kiểm tra restore hoặc mã hóa backup.",
        "Elasticsearch tắt xpack security trong Compose, phù hợp mạng nội bộ thử nghiệm nhưng không nên công bố trực tiếp.",
        "Nginx hiện chưa có cấu hình TLS và header bảo mật production đầy đủ.",
        "Repository chưa có workflow CI/CD, environment approval, artifact hoặc deployment history.",
        "Bốn frontend test đang không đạt nên chưa đủ điều kiện tạo cổng phát hành bắt buộc.",
        "Chưa có Prometheus, Grafana, log tập trung, tracing hoặc cảnh báo p95 latency và tỷ lệ crawl lỗi.",
    ])

    heading(doc, "5.3 Hướng phát triển trong tương lai", 2)
    add_numbered(doc, [
        "Sửa frontend test isolation và thêm E2E cho đăng nhập, tìm phòng, lưu tin, đăng phòng và quản trị nguồn.",
        "Tạo GitHub Actions CI cho Python 3.11 và Node 22; bảo vệ branch main bằng required checks.",
        "Tạo environment staging và production, yêu cầu phê duyệt trước deploy, dùng secret thay vì key trong YAML.",
        "Dùng container registry để build một lần và deploy đúng digest thay vì build lại trực tiếp trên EC2.",
        "Bổ sung TLS tự động, backup PostgreSQL, kiểm tra restore và chính sách retention uploads.",
        "Tách PostgreSQL sang Amazon RDS và dữ liệu tĩnh sang S3 khi cần độ bền và khả năng mở rộng cao hơn.",
        "Tách Elasticsearch, Redis và worker khỏi EC2 đơn; cân nhắc ECS hoặc Kubernetes khi tải và yêu cầu HA đủ lớn.",
        "Bổ sung metrics, dashboard, cảnh báo và runbook xử lý sự cố cho API, crawler, database và AI cost.",
    ])

    heading(doc, "TÀI LIỆU THAM KHẢO", 1)
    refs = [
        "[1] Docker Documentation. How Compose works. https://docs.docker.com/compose/intro/compose-application-model/",
        "[2] Docker Documentation. Docker Compose CLI reference. https://docs.docker.com/reference/cli/docker/compose/",
        "[3] Docker Documentation. Install Docker Engine on Ubuntu. https://docs.docker.com/engine/install/ubuntu/",
        "[4] Amazon Web Services. Get started with Amazon EC2. https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/EC2_GetStarted.html",
        "[5] Amazon Web Services. Create a security group for an EC2 instance. https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/creating-security-group.html",
        "[6] Amazon Web Services. Connect to an EC2 instance. https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/connect.html",
        "[7] NGINX Documentation. NGINX Reverse Proxy. https://docs.nginx.com/nginx/admin-guide/web-server/reverse-proxy/",
        "[8] GitHub Documentation. Continuous integration with GitHub Actions. https://docs.github.com/en/actions/get-started/continuous-integration",
        "[9] GitHub Documentation. Managing environments for deployment. https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments",
        "[10] Canonical. Ubuntu Documentation. https://documentation.ubuntu.com/",
    ]
    for ref in refs:
        p = doc.add_paragraph()
        p.paragraph_format.left_indent = Cm(0.5)
        p.paragraph_format.first_line_indent = Cm(-0.5)
        p.paragraph_format.line_spacing = 1.15
        p.paragraph_format.space_after = Pt(4)
        set_run_font(p.add_run(ref), size=10.5)

    heading(doc, "PHỤ LỤC LỆNH KIỂM TRA VÀ TRIỂN KHAI", 1)
    add_table(doc, ["Mục đích", "Lệnh"], [
        ("Kiểm tra Compose", "docker compose config --quiet"),
        ("Build và chạy", "docker compose up -d --build"),
        ("Xem trạng thái", "docker compose ps --all"),
        ("Xem log", "docker compose logs -f api web worker beat"),
        ("Health API", "curl -f http://127.0.0.1:8000/api/health"),
        ("Backend test", "python -m pytest -q tests"),
        ("Frontend test", "npm test"),
        ("Typecheck", "npm run typecheck"),
        ("Build frontend", "npm run build"),
        ("Migration", "alembic upgrade head"),
        ("Dừng giữ dữ liệu", "docker compose down"),
        ("Xóa volume", "docker compose down -v  chỉ dùng khi chấp nhận mất dữ liệu"),
    ], widths=[2.0, 4.4], font_size=9)

    doc.core_properties.title = "Báo cáo triển khai hệ thống Phòng Ơi với Docker và DevOps"
    doc.core_properties.subject = "Docker Compose Nginx AWS EC2 và GitHub Actions"
    doc.core_properties.author = "Nhóm Phòng Ơi"
    doc.core_properties.keywords = "Phòng Ơi, Docker, DevOps, AWS EC2, Nginx, GitHub Actions"
    doc.settings.update_fields_on_open = True
    DOCS.mkdir(parents=True, exist_ok=True)
    doc.save(OUT)
    print(OUT)


if __name__ == "__main__":
    build()
