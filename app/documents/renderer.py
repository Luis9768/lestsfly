"""Dual-format (ATS and Descriptive) resume renderer for HTML, PDF, and DOCX."""

from __future__ import annotations

import unicodedata
import html
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Inches, Mm, Pt, RGBColor

PDF_TIMEOUT_SECONDS = 60

# Not allowed in XML: python-docx raises on them and browsers show replacement boxes.
_INVALID_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff\ufffe\uffff]")

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"

MODE_CONFIG: dict[str, dict[str, str]] = {
    "ats": {
        "template": "cv_ats.html",
        "summary_key": "ats",
        "bullets_key": "ats_bullets",
        "section_projects": "Projetos em Destaque",
    },
    "descriptive": {
        "template": "cv_descritivo.html",
        "summary_key": "descriptive",
        "bullets_key": "descriptive_bullets",
        "section_projects": "Projetos e Entregas em Destaque",
    },
}

BROWSER_CANDIDATES = [
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
]


def load_resume(resume_path: Path) -> dict[str, Any]:
    """Load structured master resume JSON data."""
    with resume_path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _clean(value: Any) -> Any:
    """Strip characters that neither format can hold from every string in the resume."""
    if isinstance(value, str):
        return _INVALID_CHARS_RE.sub(" ", value)
    if isinstance(value, list):
        return [_clean(item) for item in value]
    if isinstance(value, dict):
        return {key: _clean(item) for key, item in value.items()}
    return value


def _esc(value: str) -> str:
    return html.escape(value, quote=True)


def _contact_lines(personal: dict[str, str]) -> list[list[str]]:
    """Contact data on one line and profile links on another, so neither wraps mid-address."""
    lines = [("city", "phone", "email"), ("linkedin", "github")]
    parts = [[personal[key] for key in keys if personal.get(key)] for keys in lines]
    return [line for line in parts if line]


def _split_links(links: str) -> list[str]:
    return [link.strip() for link in links.split(" · ") if link.strip()]


def _unbroken(parts: list[str], separator: str) -> str:
    return separator.join(f'<span class="nowrap">{_esc(part)}</span>' for part in parts)


def _render_bullets_html(bullets: list[str]) -> str:
    items = "".join(f"<li>{_esc(item)}</li>" for item in bullets)
    return f"<ul>{items}</ul>"


def _render_experiences_html(experiences: list[dict[str, Any]], bullets_key: str) -> str:
    blocks: list[str] = []
    for exp in experiences:
        header = f"{_esc(exp['company'])} — {_esc(exp['role'])} | {_esc(exp['period'])}"
        bullets = _render_bullets_html(exp.get(bullets_key, []))
        blocks.append(
            f'<div class="entry"><div class="entry-header">{header}</div>{bullets}</div>'
        )
    return "\n".join(blocks)


def _render_projects_html(
    projects: list[dict[str, Any]], bullets_key: str, mode: str
) -> str:
    blocks: list[str] = []
    for proj in projects:
        header = _esc(proj["name"])
        links = _unbroken(_split_links(proj.get("links", "")), " · ")
        sub_lines = "".join(
            f'<div class="entry-sub">{line}</div>' for line in (_esc(proj.get("context", "")), links) if line
        )
        stack_html = (
            f'<div class="stack-line"><strong>Stack:</strong> {_esc(proj["stack"])}</div>'
            if mode == "descriptive" and proj.get("stack")
            else ""
        )
        bullets = _render_bullets_html(proj.get(bullets_key, []))
        blocks.append(
            f'<div class="entry"><div class="entry-header">{header}</div>'
            f"{sub_lines}{stack_html}{bullets}</div>"
        )
    return "\n".join(blocks)


def render_resume_html(resume: dict[str, Any], mode: str) -> str:
    """Render an HTML string for either 'ats' or 'descriptive' mode."""
    if mode not in MODE_CONFIG:
        raise ValueError(f"Unsupported mode '{mode}'. Expected one of {list(MODE_CONFIG)}")

    cfg = MODE_CONFIG[mode]
    template_text = (TEMPLATES_DIR / cfg["template"]).read_text(encoding="utf-8")

    resume = _clean(resume)
    personal = resume["personal"]
    skills_html = "\n".join(
        f"<li><strong>{_esc(s['category'])}:</strong> {_esc(s['items'])}</li>"
        for s in resume["skills"]
    )
    education_html = "\n".join(
        f"<li><strong>{_esc(edu['degree'])}</strong> — {_esc(edu['institution'])} ({_esc(edu['status'])})</li>"
        for edu in resume["education"]
    )
    languages_html = "\n".join(f"<li>{_esc(lang)}</li>" for lang in resume["languages"])

    replacements = {
        "{{FULL_NAME}}": _esc(personal["full_name"]),
        "{{CONTACT_LINE}}": "<br />".join(_unbroken(line, " | ") for line in _contact_lines(personal)),
        "{{HEADLINE}}": _esc(resume["headline"]),
        "{{SUMMARY}}": _esc(resume["summary"][cfg["summary_key"]]),
        "{{SKILLS_ITEMS}}": skills_html,
        "{{EXPERIENCES_HTML}}": _render_experiences_html(
            resume["experiences"], cfg["bullets_key"]
        ),
        "{{PROJECTS_HTML}}": _render_projects_html(
            resume["projects"], cfg["bullets_key"], mode
        ),
        "{{EDUCATION_ITEMS}}": education_html,
        "{{LANGUAGE_ITEMS}}": languages_html,
    }

    # Single pass: a "{{SUMMARY}}" inside the resume content must stay plain text.
    return re.sub(r"\{\{[A-Z_]+\}\}", lambda match: replacements[match.group(0)], template_text)


def find_headless_browser() -> Path:
    """Locate Chrome or Edge executable for headless PDF generation."""
    for candidate in BROWSER_CANDIDATES:
        if candidate.exists():
            return candidate
    for exe in ("chrome", "msedge", "google-chrome", "chromium"):
        resolved = shutil.which(exe)
        if resolved:
            return Path(resolved)
    raise FileNotFoundError("No Chrome or Microsoft Edge binary found for PDF rendering.")


def export_pdf_from_html(html_content: str, output_pdf: Path) -> Path:
    """Render HTML into a selectable-text A4 PDF using headless Chromium."""
    output_pdf.parent.mkdir(parents=True, exist_ok=True)
    browser = find_headless_browser()
    # A leftover file would make a failed render look successful.
    output_pdf.unlink(missing_ok=True)

    # Chrome may still hold profile files for a moment after exiting on Windows.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
        html_file = Path(tmp_dir) / "resume.html"
        html_file.write_text(html_content, encoding="utf-8")
        cmd = [
            str(browser),
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--no-pdf-header-footer",
            "--no-first-run",
            # Own profile, so an open Chrome window cannot take over the request.
            f"--user-data-dir={Path(tmp_dir).resolve() / 'profile'}",
            f"--print-to-pdf={output_pdf.resolve()}",
            html_file.resolve().as_uri(),
        ]
        result = subprocess.run(
            cmd, capture_output=True, text=True, errors="replace", check=False, timeout=PDF_TIMEOUT_SECONDS
        )
        if result.returncode != 0 or not output_pdf.exists():
            raise RuntimeError(
                f"Failed to render PDF ({result.returncode}): {result.stderr.strip()}"
            )
    return output_pdf


def _add_section_heading(doc: Document, title: str, accent_rgb: RGBColor) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(8)
    p.paragraph_format.space_after = Pt(3)
    p.paragraph_format.keep_with_next = True
    run = p.add_run(title.upper())
    run.bold = True
    run.font.size = Pt(10.5)
    run.font.name = "Arial"
    run.font.color.rgb = accent_rgb


def _add_bullet(doc: Document, prefix: str | None, text: str) -> None:
    p = doc.add_paragraph(style="List Bullet")
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(2)
    if prefix:
        lead = p.add_run(prefix)
        lead.bold = True
        lead.font.size = Pt(9.5)
        lead.font.name = "Arial"
    body = p.add_run(text)
    body.font.size = Pt(9.5)
    body.font.name = "Arial"


def export_docx(resume: dict[str, Any], mode: str, output_docx: Path) -> Path:
    """Export resume as a clean DOCX file for ATS or Descriptive mode."""
    if mode not in MODE_CONFIG:
        raise ValueError(f"Unsupported mode '{mode}'. Expected one of {list(MODE_CONFIG)}")

    cfg = MODE_CONFIG[mode]
    resume = _clean(resume)
    accent = RGBColor(17, 17, 17) if mode == "ats" else RGBColor(30, 58, 138)
    doc = Document()

    doc.core_properties.author = resume["personal"]["full_name"]
    doc.core_properties.title = f"{resume['personal']['full_name']} - Currículo"
    doc.core_properties.comments = ""

    for section in doc.sections:
        section.page_width = Mm(210)
        section.page_height = Mm(297)
        section.top_margin = Inches(0.5)
        section.bottom_margin = Inches(0.5)
        section.left_margin = Inches(0.55)
        section.right_margin = Inches(0.55)

    personal = resume["personal"]
    name_p = doc.add_paragraph()
    name_p.alignment = WD_ALIGN_PARAGRAPH.LEFT
    name_p.paragraph_format.space_after = Pt(2)
    name_run = name_p.add_run(personal["full_name"])
    name_run.bold = True
    name_run.font.size = Pt(15)
    name_run.font.name = "Arial"

    for line in _contact_lines(personal):
        contact_p = doc.add_paragraph()
        contact_p.paragraph_format.space_after = Pt(1)
        contact_run = contact_p.add_run(" | ".join(line))
        contact_run.font.size = Pt(9)
        contact_run.font.name = "Arial"

    head_p = doc.add_paragraph()
    head_p.paragraph_format.space_after = Pt(4)
    head_run = head_p.add_run(resume["headline"])
    head_run.bold = True
    head_run.font.size = Pt(10)
    head_run.font.name = "Arial"
    head_run.font.color.rgb = accent

    _add_section_heading(doc, "Resumo Profissional", accent)
    sum_p = doc.add_paragraph(resume["summary"][cfg["summary_key"]])
    sum_p.paragraph_format.space_after = Pt(3)
    for r in sum_p.runs:
        r.font.size = Pt(9.5)
        r.font.name = "Arial"

    def write_skills() -> None:
        _add_section_heading(doc, "Competências Técnicas", accent)
        for skill in resume["skills"]:
            _add_bullet(doc, f"{skill['category']}: ", skill["items"])

    def write_experiences() -> None:
        _add_section_heading(doc, "Experiência Profissional", accent)
        for exp in resume["experiences"]:
            ep = doc.add_paragraph()
            ep.paragraph_format.space_before = Pt(3)
            ep.paragraph_format.space_after = Pt(1)
            ep.paragraph_format.keep_with_next = True
            er = ep.add_run(f"{exp['company']} — {exp['role']} | {exp['period']}")
            er.bold = True
            er.font.size = Pt(9.8)
            er.font.name = "Arial"
            for b in exp[cfg["bullets_key"]]:
                _add_bullet(doc, None, b)

    def write_projects() -> None:
        _add_section_heading(doc, cfg["section_projects"], accent)
        for proj in resume["projects"]:
            pp = doc.add_paragraph()
            pp.paragraph_format.space_before = Pt(3)
            pp.paragraph_format.space_after = Pt(1)
            pp.paragraph_format.keep_with_next = True
            pr = pp.add_run(proj["name"])
            pr.bold = True
            pr.font.size = Pt(9.8)
            pr.font.name = "Arial"

            for sub in filter(None, (proj.get("context", ""), proj.get("links", ""))):
                sp = doc.add_paragraph(sub)
                sp.paragraph_format.space_after = Pt(1)
                sp.paragraph_format.keep_with_next = True
                for r in sp.runs:
                    r.font.size = Pt(8.8)
                    r.font.name = "Arial"

            if mode == "descriptive" and proj.get("stack"):
                stp = doc.add_paragraph()
                stp.paragraph_format.space_after = Pt(1)
                stp.paragraph_format.keep_with_next = True
                s_lbl = stp.add_run("Stack: ")
                s_lbl.bold = True
                s_lbl.font.size = Pt(8.8)
                s_lbl.font.name = "Arial"
                s_val = stp.add_run(proj["stack"])
                s_val.font.size = Pt(8.8)
                s_val.font.name = "Arial"

            for b in proj[cfg["bullets_key"]]:
                _add_bullet(doc, None, b)

    if mode == "ats":
        write_skills()
        write_experiences()
        write_projects()
    else:
        write_experiences()
        write_projects()
        write_skills()

    _add_section_heading(doc, "Formação Acadêmica", accent)
    for edu in resume["education"]:
        _add_bullet(doc, f"{edu['degree']} — ", f"{edu['institution']} ({edu['status']})")

    _add_section_heading(doc, "Idiomas", accent)
    for lang in resume["languages"]:
        _add_bullet(doc, None, lang)

    output_docx.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(output_docx))
    return output_docx


def candidate_file_prefix(resume: dict[str, Any]) -> str:
    """First two names of the resume owner, safe for file names: "ANA MARIA SILVA" -> "Ana_Maria"."""
    plain = unicodedata.normalize("NFKD", resume["personal"].get("full_name", "")).encode("ascii", "ignore").decode()
    return "_".join(word.capitalize() for word in re.findall(r"[A-Za-z]+", plain)[:2]) or "Curriculo"


def build_both_base_formats(
    master_resume_path: Path, output_dir: Path
) -> dict[str, dict[str, Path]]:
    """Generate PDF and DOCX outputs for both ATS and Descriptive modes."""
    resume = load_resume(master_resume_path)
    results: dict[str, dict[str, Path]] = {}

    prefix = candidate_file_prefix(resume)
    file_stems = {
        "ats": f"{prefix}_Curriculo_Base_ATS",
        "descriptive": f"{prefix}_Curriculo_Base_Descritivo",
    }

    for mode, stem in file_stems.items():
        html_content = render_resume_html(resume, mode)
        pdf_path = export_pdf_from_html(html_content, output_dir / f"{stem}.pdf")
        docx_path = export_docx(resume, mode, output_dir / f"{stem}.docx")
        results[mode] = {"pdf": pdf_path, "docx": docx_path}

    return results
