"""Подробный Excel-отчёт по складу авто (openpyxl)."""
from collections import defaultdict
from decimal import Decimal
from io import BytesIO

from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .models import VehicleLog

MONEY = '#,##0.00'
D0 = Decimal('0')

HEAD_FILL = PatternFill('solid', fgColor='1E293B')
HEAD_FONT = Font(bold=True, color='FFFFFF')
TOTAL_FILL = PatternFill('solid', fgColor='F1F5F9')
TITLE_FONT = Font(bold=True, size=14)
BOLD = Font(bold=True)
RED, GREEN = Font(color='B91C1C'), Font(color='15803D')
THIN = Side(style='thin', color='E2E8F0')
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
WRAP = Alignment(wrap_text=True, vertical='top')


def _user(u):
    return (u.get_full_name() or u.username) if u else ''


def _place(blk, text):
    if blk:
        return f'{blk.residential_complex.name} / Блок {blk.name}'
    return text or ''


def _result(t):
    """Результат по сделке: расход − приход (только если машина ушла). >0 — выгода, <0 — убыток."""
    return (t.amount_out - t.amount_in) if t.amount_out else None


def _local(dt):
    return timezone.localtime(dt).replace(tzinfo=None) if dt else None


def _table(ws, row, headers, rows, money_cols=(), widths=None, totals=None):
    """Шапка + строки + (опционально) строка итогов с формулами SUM. Возвращает следующую свободную строку."""
    first = row
    for c, h in enumerate(headers, 1):
        cell = ws.cell(row=row, column=c, value=h)
        cell.fill, cell.font, cell.border = HEAD_FILL, HEAD_FONT, BORDER
        cell.alignment = Alignment(wrap_text=True, vertical='center')
    ws.row_dimensions[row].height = 32
    for values in rows:
        row += 1
        for c, v in enumerate(values, 1):
            cell = ws.cell(row=row, column=c, value=v)
            cell.border = BORDER
            cell.alignment = WRAP
            if c in money_cols:
                cell.number_format = MONEY
            elif hasattr(v, 'year') and not hasattr(v, 'hour'):
                cell.number_format = 'DD.MM.YYYY'
            elif hasattr(v, 'hour'):
                cell.number_format = 'DD.MM.YYYY HH:MM'
    if totals and rows:
        row += 1
        ws.cell(row=row, column=1, value=totals)
        for c in range(1, len(headers) + 1):
            cell = ws.cell(row=row, column=c)
            cell.fill, cell.font, cell.border = TOTAL_FILL, BOLD, BORDER
            if c in money_cols:
                col = get_column_letter(c)
                cell.value = f'=SUM({col}{first + 1}:{col}{row - 1})'
                cell.number_format = MONEY
    for i, w in enumerate(widths or [], 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    return row + 1


def build_report(transactions, filters_text, user, abs_url):
    wb = Workbook()
    now = timezone.localtime()

    # ── 1. Сводка ────────────────────────────────────────────────────────────
    ws = wb.active
    ws.title = 'Сводка'
    total_in = sum((t.amount_in for t in transactions), D0)
    total_out = sum((t.amount_out for t in transactions), D0)
    gone = [t for t in transactions if t.amount_out]
    profit = sum((_result(t) for t in gone if _result(t) > 0), D0)
    deficit = sum((-_result(t) for t in gone if _result(t) < 0), D0)
    stock = [t for t in transactions if not t.is_sold]
    sold = [t for t in transactions if t.is_sold]

    ws['A1'] = 'Склад авто — отчёт'
    ws['A1'].font = TITLE_FONT
    ws['A2'] = f'Сформирован: {now:%d.%m.%Y %H:%M} · {_user(user)}'
    ws['A3'] = f'Фильтры: {filters_text}'
    summary = [
        ('Всего операций', len(transactions), None),
        ('В наличии (не проданы), шт.', len(stock), None),
        ('В наличии — сумма прихода', sum((t.amount_in for t in stock), D0), MONEY),
        ('Проданы / переданы, шт.', len(sold), None),
        ('Итого приход', total_in, MONEY),
        ('Итого расход', total_out, MONEY),
        ('Сделок с расходом, шт.', len(gone), None),
        ('Выгода по сделкам (расход > прихода)', profit, MONEY),
        ('Убыток по сделкам (расход < прихода)', deficit, MONEY),
        ('Итог по сделкам (выгода − убыток)', profit - deficit, MONEY),
        ('С тех. паспортом, шт.', sum(1 for t in transactions if t.image_passport), None),
        ('С фото, шт.', sum(1 for t in transactions if t.image), None),
        ('Без VIN, шт.', sum(1 for t in transactions if not t.vin), None),
    ]
    for i, (label, value, fmt) in enumerate(summary, 5):
        ws.cell(row=i, column=1, value=label).border = BORDER
        cell = ws.cell(row=i, column=2, value=value)
        cell.border, cell.font = BORDER, BOLD
        if fmt:
            cell.number_format = fmt
    ws.cell(row=14, column=2).font = Font(bold=True, color='15803D' if profit >= deficit else 'B91C1C')
    ws.column_dimensions['A'].width = 42
    ws.column_dimensions['B'].width = 22

    # ── 2. Операции — всё по каждой машине ──────────────────────────────────
    ws = wb.create_sheet('Операции')
    headers = ['№', 'Дата', 'Автомобиль', 'VIN', 'Компания', 'Откуда поступила (объект)', 'Приход',
               'Подрядчик / кому ушла', 'Объект расхода', 'За что / назначение', 'Расход',
               'Результат (расход − приход)', 'Статус', 'Тех. паспорт', 'Фото', 'Примечания',
               'Файл импорта', 'Добавил', 'Когда добавлена', 'Последнее изменение — кто', 'Когда изменена', 'ID']
    rows = []
    for n, t in enumerate(transactions, 1):
        rows.append([
            n, t.date, t.vehicle_name, t.vin, t.organization.name if t.organization else '',
            _place(t.source_block, t.source_text), t.amount_in,
            t.counterparty, _place(t.target_block, t.target_text), t.purpose, t.amount_out,
            _result(t), 'Продана' if t.is_sold else 'В наличии',
            'есть' if t.image_passport else 'нет', 'есть' if t.image else 'нет', t.notes,
            t.source_file, _user(t.created_by), _local(t.created_at),
            _user(t.updated_by), _local(t.updated_at), t.pk,
        ])
    last = _table(ws, 1, headers, rows, money_cols=(7, 11, 12), totals='Итого',
                  widths=[5, 11, 34, 20, 22, 28, 15, 28, 28, 28, 15, 16, 11, 11, 8, 30, 20, 18, 17, 18, 17, 7])
    for r in range(2, len(rows) + 2):
        res = ws.cell(row=r, column=12)
        if isinstance(res.value, Decimal) and res.value:
            res.font = GREEN if res.value > 0 else RED
        # ссылки на фото и паспорт
        t = transactions[r - 2]
        for col, f in ((15, t.image), (14, t.image_passport)):
            if f:
                cell = ws.cell(row=r, column=col)
                cell.hyperlink = abs_url(f.url)
                cell.font = Font(color='2563EB', underline='single')
    ws.freeze_panes = 'D2'
    ws.auto_filter.ref = f'A1:{get_column_letter(len(headers))}{len(rows) + 1}'

    # ── 3. По объектам (блокам) ─────────────────────────────────────────────
    ws = wb.create_sheet('По объектам')
    agg = defaultdict(lambda: [0, D0, 0, D0])          # пришло шт, приход, ушло шт, расход
    for t in transactions:
        src = _place(t.source_block, t.source_text) or 'Не указан'
        agg[src][0] += 1
        agg[src][1] += t.amount_in
        if t.amount_out or t.target_block or t.target_text:
            dst = _place(t.target_block, t.target_text) or 'Не указан'
            agg[dst][2] += 1
            agg[dst][3] += t.amount_out
    rows = [[k, v[0], v[1], v[2], v[3], v[3] - v[1]] for k, v in sorted(agg.items(), key=lambda kv: -(kv[1][1] + kv[1][3]))]
    _table(ws, 1, ['Объект', 'Поступило машин, шт.', 'Сумма поступления', 'Ушло машин в зачёт, шт.',
                   'Сумма расхода (зачёт)', 'Расход − поступление'],
           rows, money_cols=(3, 5, 6), totals='Итого', widths=[40, 16, 20, 18, 20, 20])
    ws.freeze_panes = 'A2'

    # ── 4. По подрядчикам и компаниям ───────────────────────────────────────
    ws = wb.create_sheet('По подрядчикам')
    agg = defaultdict(lambda: [0, D0, D0])
    for t in gone:
        a = agg[t.counterparty.strip() or 'Не указан']
        a[0] += 1
        a[1] += t.amount_in
        a[2] += t.amount_out
    rows = [[k, v[0], v[1], v[2], v[2] - v[1]] for k, v in sorted(agg.items(), key=lambda kv: -kv[1][2])]
    nxt = _table(ws, 1, ['Подрядчик', 'Машин передано, шт.', 'Приход по этим машинам', 'Зачтено (расход)',
                         'Результат (расход − приход)'],
                 rows, money_cols=(3, 4, 5), totals='Итого', widths=[40, 16, 22, 20, 22])

    agg = defaultdict(lambda: [0, 0, D0, D0])          # всего, в наличии, приход, расход
    for t in transactions:
        a = agg[t.organization.name if t.organization else 'Без компании']
        a[0] += 1
        a[1] += 0 if t.is_sold else 1
        a[2] += t.amount_in
        a[3] += t.amount_out
    ws.cell(row=nxt + 1, column=1, value='По компаниям').font = Font(bold=True, size=12)
    _table(ws, nxt + 2, ['Компания', 'Операций', 'В наличии, шт.', 'Приход', 'Расход'],
           [[k, *v] for k, v in sorted(agg.items())], money_cols=(4, 5), totals='Итого')

    # ── 5. По месяцам ───────────────────────────────────────────────────────
    ws = wb.create_sheet('По месяцам')
    agg = defaultdict(lambda: [0, D0, 0, D0])
    for t in transactions:
        a = agg[(t.date.year, t.date.month)]
        a[0] += 1
        a[1] += t.amount_in
        if t.amount_out:
            a[2] += 1
            a[3] += t.amount_out
    rows = [[f'{m:02d}.{y}', *v, v[3] - v[1]] for (y, m), v in sorted(agg.items())]
    _table(ws, 1, ['Месяц', 'Операций', 'Приход', 'Из них с расходом, шт.', 'Расход', 'Расход − приход'],
           rows, money_cols=(3, 5, 6), totals='Итого', widths=[12, 12, 20, 18, 20, 20])

    # ── 6. История действий ─────────────────────────────────────────────────
    ws = wb.create_sheet('История')
    logs = (VehicleLog.objects.filter(transaction__in=[t.pk for t in transactions])
            .select_related('user').order_by('created_at', 'id'))
    rows = [[_local(l.created_at), _user(l.user) or 'неизвестно', l.get_action_display(), l.vehicle_name,
             l.transaction_id, l.changes] for l in logs]
    _table(ws, 1, ['Когда', 'Кто', 'Действие', 'Автомобиль', 'ID операции', 'Что изменилось'],
           rows, widths=[17, 20, 16, 34, 11, 70])
    ws.freeze_panes = 'A2'

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()
