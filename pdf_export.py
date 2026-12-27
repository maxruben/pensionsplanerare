"""PDF-export av en plan (reportlab). Försäkringsnummer tas aldrig med.
"""

import io
from datetime import date

from matplotlib.figure import Figure
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import (
    Image, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
)

from parsing import ParsedPlan
from app_common import COLUMN_DESCRIPTIONS, KVAR_LABELS
from calc import CalculatedPlan, fmt_kr


# ---------------------------------------------------------------------------
# PDF-export
# ---------------------------------------------------------------------------

def export_to_pdf(
    filename: str,
    plan_name: str,
    sparande: float,
    cost_brackets: list,
    parsed: ParsedPlan,
    calc: CalculatedPlan,
    fig: Figure,
):
    pdf_title = f"Plan {plan_name}" if plan_name else "Pensionsplan"
    doc = SimpleDocTemplate(
        filename,
        pagesize=landscape(A4),
        leftMargin=1.5*cm, rightMargin=1.5*cm,
        topMargin=1.5*cm, bottomMargin=1.5*cm,
        title=pdf_title,
    )
    styles = getSampleStyleSheet()
    story = []

    story.append(Paragraph(f"<b>{pdf_title}</b>", styles['Title']))
    story.append(Paragraph(f"Skapad: {date.today().isoformat()}", styles['Normal']))
    story.append(Paragraph(f"Sparande: {fmt_kr(sparande)} kr", styles['Normal']))
    story.append(Spacer(1, 0.4*cm))

    # Kostnadsbrytpunkter och försäkringar sida vid sida
    cost_data = [['Upp till ålder', 'Utgift/mån']]
    for age, c in cost_brackets:
        cost_data.append([str(age), fmt_kr(c)])
    cost_table = Table(cost_data, colWidths=[3*cm, 3*cm])
    cost_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.lightgrey),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('ALIGN', (1, 1), (-1, -1), 'RIGHT'),
        ('FONTSIZE', (0, 0), (-1, -1), 9),
    ]))

    ins_data = [['Försäkring', 'Start', 'Längd']]
    for ins in parsed.insurances:
        start = f"{ins.start[0]}-{ins.start[1]:02d}" if ins.start else ''
        dur = f"{ins.duration[0]} år, {ins.duration[1]} mån" if ins.duration else 'Livsvarigt'
        ins_data.append([ins.name, start, dur])
    ins_table = Table(ins_data, colWidths=[9*cm, 3*cm, 4*cm])
    ins_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.lightgrey),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
        ('FONTSIZE', (0, 0), (-1, -1), 9),
    ]))

    layout = Table([[cost_table, ins_table]], colWidths=[7*cm, 17*cm])
    layout.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP')]))
    story.append(layout)
    story.append(PageBreak())

    # Diagram på egen sida — fyller höjden
    # Rita tillfälligt om figuren med högre aspect-ratio för PDF (utan att påverka GUI)
    buf = io.BytesIO()
    orig_size = fig.get_size_inches()
    try:
        fig.set_size_inches(10, 6.5)
        fig.savefig(buf, format='png', dpi=150, bbox_inches='tight')
    finally:
        fig.set_size_inches(orig_size)
    buf.seek(0)
    story.append(Image(buf, width=26*cm, height=17*cm))
    story.append(PageBreak())

    # Årlig sammanfattning
    story.append(Paragraph("<b>Årlig sammanfattning</b>", styles['Heading2']))
    story.append(Spacer(1, 0.2*cm))
    # Kolumnbeskrivning som hjälp att tolka tabellen
    story.append(Paragraph("<b>Kolumnbeskrivning</b>", styles['Heading4']))
    desc_data = [[term, desc] for term, desc in COLUMN_DESCRIPTIONS]
    desc_table = Table(desc_data, colWidths=[3*cm, 12*cm])
    desc_table.setStyle(TableStyle([
        ('FONTSIZE', (0, 0), (-1, -1), 9),
        ('FONTNAME', (0, 0), (0, -1), 'Helvetica-Bold'),
        ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ('RIGHTPADDING', (0, 0), (-1, -1), 4),
        ('TOPPADDING', (0, 0), (-1, -1), 0),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 1),
    ]))
    story.append(desc_table)
    story.append(Spacer(1, 0.3*cm))
    yr_data = [['År', 'Ålder', 'Diff/år',
                'Ack diff #1', KVAR_LABELS[0],
                'Ack diff #2', KVAR_LABELS[1],
                'Ack diff #3', KVAR_LABELS[2]]]
    for y in calc.yearly:
        yr_data.append([
            str(y.year), str(y.age),
            fmt_kr(y.overskott_ar),
            fmt_kr(y.acc_1), fmt_kr(y.kvar_1),
            fmt_kr(y.acc_2), fmt_kr(y.kvar_2),
            fmt_kr(y.acc_3), fmt_kr(y.kvar_3),
        ])
    yr_table = Table(yr_data, repeatRows=1, colWidths=[1.5*cm, 1.5*cm] + [2.5*cm]*7)
    yr_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.lightgrey),
        ('GRID', (0, 0), (-1, -1), 0.3, colors.grey),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('ALIGN', (2, 1), (-1, -1), 'RIGHT'),
        ('FONTSIZE', (0, 0), (-1, -1), 8),
    ]))
    story.append(yr_table)

    doc.build(story)
