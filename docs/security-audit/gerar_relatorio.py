"""Gera o PDF a partir da revisão registrada em auditoria.json.

Em um ambiente virtual: python -m pip install reportlab
Depois: python docs/security-audit/gerar_relatorio.py
"""

import json
from collections import Counter
from pathlib import Path
from textwrap import wrap
from xml.sax.saxutils import escape

from reportlab.graphics.shapes import Circle, Drawing, Rect, String, Wedge
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
)


HERE = Path(__file__).resolve().parent
OUTPUT = HERE / "relatorio-auditoria-seguranca.pdf"
INK = "#1D2927"
MUTED = "#475956"
LINE = "#D4DFDA"
PAPER = "#F3F6F3"
GREEN = "#059669"
SEVERITIES = {
    "Crítica": "#B91C1C", "Alta": "#EA580C", "Média": "#D97706",
    "Baixa": "#2563EB", "Informativa": "#62716F",
}
MARGIN = 20 * mm
WIDTH = A4[0] - 2 * MARGIN


def para(value, *, size=10, leading=None, font="Helvetica", color=INK, align=0):
    style = ParagraphStyle(
        "texto", fontName=font, fontSize=size, leading=leading or size * 1.36,
        textColor=colors.HexColor(color), alignment=align, splitLongWords=1,
    )
    return Paragraph(escape(str(value)).replace("\n", "<br/>"), style)


def heading(title, subtitle=""):
    parts = [para(title, font="Times-Bold", size=28, leading=32), Spacer(1, 7)]
    if subtitle:
        parts += [para(subtitle, color=MUTED), Spacer(1, 13)]
    return parts


def table(headers, rows, widths, size=9):
    header = [para(v, font="Helvetica-Bold", size=8.5, color="#FFFFFF") for v in headers]
    data = [header]
    for row in rows:
        data.append([para(v, size=size) if isinstance(v, str) else v for v in row])
    result = Table(data, colWidths=[WIDTH * w for w in widths], repeatRows=1, hAlign="LEFT")
    result.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"), ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(INK)),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor(PAPER)]),
        ("LINEBELOW", (0, -1), (-1, -1), .5, colors.HexColor(LINE)),
        ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    return result


def chip(label):
    badge = Table([[para(label, font="Helvetica-Bold", size=8, color="#FFFFFF", align=TA_CENTER)]],
                  colWidths=[61], hAlign="LEFT")
    badge.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(SEVERITIES[label])),
        ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    return badge


def charts(findings, categories):
    counts = Counter(f["severity"] for f in findings)
    totals = Counter(f["category"] for f in findings)
    fig = Drawing(WIDTH, 160)

    def label(x, y, text, size=9, bold=False):
        fig.add(String(x, y, text, fontName="Helvetica-Bold" if bold else "Helvetica",
                       fontSize=size, fillColor=colors.HexColor(INK)))

    label(0, 147, "Por severidade", 12, True)
    label(244, 147, "Por categoria", 12, True)
    start = 90
    for index, (name, color) in enumerate(SEVERITIES.items()):
        count = counts[name]
        angle = 360 * count / max(1, len(findings))
        if count:
            fig.add(Wedge(55, 81, 45, start, start + angle, strokeColor=colors.white,
                          strokeWidth=1, fillColor=colors.HexColor(color)))
        start += angle
        y = 118 - 20 * index
        fig.add(Rect(116, y - 1, 7, 7, strokeColor=None, fillColor=colors.HexColor(color)))
        label(129, y, f"{name}   {count}")
    fig.add(Circle(55, 81, 29, strokeColor=None, fillColor=colors.white))
    fig.add(String(55, 77, str(len(findings)), textAnchor="middle",
                   fontName="Helvetica-Bold", fontSize=22, fillColor=colors.HexColor(INK)))
    for index, name in enumerate(categories):
        count = totals[name]
        y = 118 - 20 * index
        label(244, y, name, 8.5)
        fig.add(Rect(353, y, 92, 6, strokeColor=None, fillColor=colors.HexColor(PAPER)))
        if count:
            fig.add(Rect(353, y, 92 * count / max(totals.values()), 6,
                         strokeColor=None, fillColor=colors.HexColor(MUTED)))
        label(454, y, str(count), 9, True)
    return fig


def issue_panel(issue):
    lines = [
        f"--- ISSUE {issue['id']} ---", f"# [Segurança] {issue['title']}", "",
        "Labels sugeridas: security, " + issue["label"], "",
        "## Descrição", issue["description"], "", "## Evidência", *issue["evidence"],
        "", "## Impacto", issue["impact"], "", "## Correção", issue["fix"],
        "", "## Critérios de aceite", *["- [ ] " + a for a in issue["accept"]],
        f"--- FIM ISSUE {issue['id']} ---",
    ]
    # O texto permanece selecionável no PDF, inclusive marcadores de Markdown.
    formatted = []
    for line in lines:
        formatted.extend(wrap(line, 90, break_long_words=False, break_on_hyphens=False) or [""])
    box = Table([[para("\n".join(formatted), font="Courier", size=8, leading=11.8)]],
                colWidths=[WIDTH], hAlign="LEFT")
    box.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(PAPER)),
        ("BOX", (0, 0), (-1, -1), .6, colors.HexColor(LINE)),
        ("LEFTPADDING", (0, 0), (-1, -1), 13), ("RIGHTPADDING", (0, 0), (-1, -1), 13),
        ("TOPPADDING", (0, 0), (-1, -1), 12), ("BOTTOMPADDING", (0, 0), (-1, -1), 12),
    ]))
    return box


def page_frame(canvas, doc):
    canvas.saveState()
    canvas.setFillColor(colors.HexColor(MUTED))
    canvas.setStrokeColor(colors.HexColor(LINE))
    canvas.setFont("Helvetica", 8)
    canvas.drawString(MARGIN, A4[1] - 36, "Luz de Rua  /  Relatório de Auditoria de Segurança")
    canvas.line(MARGIN, A4[1] - 43, A4[0] - MARGIN, A4[1] - 43)
    canvas.line(MARGIN, 44, A4[0] - MARGIN, 44)
    canvas.drawString(MARGIN, 30, "Auditoria de aplicação   ·   28 de novembro de 2026")
    canvas.drawRightString(A4[0] - MARGIN, 30, f"Página {doc.page}")
    canvas.restoreState()


def build():
    data = json.loads((HERE / "auditoria.json").read_text(encoding="utf-8"))
    findings = data["findings"]
    story = [
        Spacer(1, 36), para("Relatório de Auditoria de Segurança — Luz de Rua",
                            font="Times-Bold", size=39, leading=42), Spacer(1, 20),
        para("28 de novembro de 2026", size=13, color=MUTED), Spacer(1, 30),
        para(data["scope"], size=12), Spacer(1, 18),
        *heading("Método"), table(["Categoria", "Aplicação à stack"], data["method"], [.29, .71]),
        Spacer(1, 17), para(data["revisions"], size=9, color=MUTED), PageBreak(),
        *heading("Resumo executivo", data["summary"]), charts(findings, [r[0] for r in data["method"]]),
        para("Pontos fortes", font="Times-Bold", size=24, color=GREEN), Spacer(1, 7),
        table(["Controle", "Evidência"], data["strengths"], [.25, .75]),
        Spacer(1, 15), para("Pontos fracos na revisão inicial", font="Helvetica-Bold", size=13),
        Spacer(1, 5), para(data["limits"]), PageBreak(),
        *heading("Achados e correções", "As linhas citadas na coluna de evidência pertencem à revisão inicial. A coluna final aponta a correção verificada."),
    ]
    details = [[chip(f["severity"]), f["file"], f["title"] + "\n" + f["condition"],
                f["resolved"]] for f in findings]
    story += [table(["Severidade", "Arquivo e linhas", "Descrição e condição", "Correção"],
                    details, [.16, .21, .35, .28], size=8.7),
              Spacer(1, 20), *heading("Recomendações priorizadas"),
              table(["Prioridade", "Ação e verificação"], data["priorities"], [.15, .85], size=9.2)]
    for section in data["coverage"]:
        story += [PageBreak(), *heading(section["title"], section["intro"]),
                  table(section["headers"], section["rows"], section["widths"], size=section.get("size", 9))]
        if section.get("note"):
            story += [Spacer(1, 13), para(section["note"], size=9, color=MUTED)]
    for issue in data["issues"]:
        story += [PageBreak(), *heading("ISSUES PARA O GITHUB",
                  "Texto para registro das correções já verificadas. O campo de evidência usa a revisão inicial."),
                  issue_panel(issue)]
    doc = SimpleDocTemplate(str(OUTPUT), pagesize=A4, leftMargin=MARGIN-6, rightMargin=MARGIN-6,
                            topMargin=61, bottomMargin=54, title="Relatório de Auditoria de Segurança — Luz de Rua",
                            author="Luz de Rua", allowSplitting=True)
    doc.build(story, onFirstPage=page_frame, onLaterPages=page_frame)
    print(OUTPUT)


if __name__ == "__main__":
    build()
