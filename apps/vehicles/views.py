from decimal import Decimal
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages
from django.db.models import Sum, Q
from django.db.models.functions import Coalesce
from django.db.models import Value
from django.utils import timezone

from apps.projects.models import Organization, Block, ResidentialComplex
from apps.core.decorators import vehicles_access_required, vehicles_write_required
from .models import VehicleTransaction, VehicleLog
from .parser import parse_vehicles_excel


# ── Helpers ───────────────────────────────────────────────────────────────────

# Поля, изменения которых пишутся в историю
_TRACKED = [
    ('date', 'Дата'), ('vehicle_name', 'Авто'), ('vin', 'VIN'), ('organization', 'Компания'),
    ('source_block', 'Объект поступления'), ('source_text', 'Поступление (текст)'),
    ('amount_in', 'Приход'), ('amount_out', 'Расход'), ('counterparty', 'Подрядчик'),
    ('target_block', 'Объект расхода'), ('target_text', 'Расход (текст)'), ('purpose', 'За что'),
    ('is_sold', 'Продана'), ('notes', 'Примечания'), ('image', 'Фото'), ('image_passport', 'Тех. паспорт'),
]


def _fmt(obj, field):
    v = getattr(obj, field)
    if field == 'is_sold':
        return 'да' if v else 'нет'
    if field in ('source_block', 'target_block'):
        return f'{v.residential_complex.name} / Блок {v.name}' if v else '—'
    if field in ('image', 'image_passport'):
        return 'есть' if v else 'нет'
    if field in ('amount_in', 'amount_out'):
        return f'{Decimal(str(v or 0)):,.2f}'.replace(',', ' ')
    if field == 'date':
        return str(v)[:10]
    if v in (None, ''):
        return '—'
    return str(v)


def _snapshot(obj):
    return {f: _fmt(obj, f) for f, _ in _TRACKED}


def _diff(before, obj):
    after = _snapshot(obj)
    return '\n'.join(f'{label}: {before[f]} → {after[f]}' for f, label in _TRACKED if before[f] != after[f])


def _log(obj, action, user, changes='', name=None):
    VehicleLog.objects.create(transaction=obj, vehicle_name=name or obj.vehicle_name, action=action,
                              changes=changes, user=user if user.is_authenticated else None)


def _block_map(blocks):
    """Build fuzzy name→block lookup for import matching."""
    mapping = {}
    for b in blocks:
        # full name
        mapping[b.residential_complex.name.lower()] = b
        # short block name variants
        for alias in [
            f'блок {b.name}'.lower(),
            f'блок-{b.name}'.lower(),
            b.name.lower(),
        ]:
            mapping[alias] = b
    return mapping


def _match_block(text, bmap):
    if not text:
        return None
    t = text.lower().strip()
    if t in bmap:
        return bmap[t]
    for key, blk in bmap.items():
        if key in t or t in key:
            return blk
    return None


# ── List / overview ───────────────────────────────────────────────────────────

def _filtered_qs(request):
    """Операции с учётом фильтров списка (?org, ?block, ?status, ?q) — общие для списка и Excel."""
    org_id   = request.GET.get('org')
    block_id = request.GET.get('block')
    status   = request.GET.get('status', '')
    q        = request.GET.get('q', '').strip()

    qs = VehicleTransaction.objects.select_related(
        'organization', 'source_block__residential_complex',
        'target_block__residential_complex', 'created_by', 'updated_by'
    )
    if org_id:
        qs = qs.filter(organization_id=org_id)
    if block_id:
        qs = qs.filter(Q(source_block_id=block_id) | Q(target_block_id=block_id))
    if status == 'available':
        qs = qs.filter(is_sold=False)
    elif status == 'sold':
        qs = qs.filter(is_sold=True)
    if q:
        qs = qs.filter(
            Q(vehicle_name__icontains=q) |
            Q(vin__icontains=q) |
            Q(counterparty__icontains=q) |
            Q(purpose__icontains=q) |
            Q(source_text__icontains=q)
        )

    return qs, org_id, block_id, status, q


@vehicles_access_required
def vehicle_list(request):
    qs, org_id, block_id, status, q = _filtered_qs(request)
    transactions = list(qs.order_by('-date', '-created_at'))

    # Totals
    total_in     = sum(t.amount_in  for t in transactions)
    total_out    = sum(t.amount_out for t in transactions)
    total_loss   = sum(t.loss for t in transactions if t.amount_out)
    total_profit  = sum(-t.loss for t in transactions if t.amount_out and t.loss < 0)
    total_deficit = sum(t.loss  for t in transactions if t.amount_out and t.loss > 0)
    in_balance        = [t for t in transactions if not t.is_sold]
    in_balance_total  = sum(t.amount_in for t in in_balance)

    orgs   = Organization.objects.order_by('name')
    blocks = Block.objects.select_related('residential_complex').order_by(
        'residential_complex__name', 'name'
    )

    context = {
        'transactions':   transactions,
        'total_in':       total_in,
        'total_out':      total_out,
        'total_loss':     total_loss,
        'total_profit':   total_profit,
        'total_deficit':  total_deficit,
        'in_balance':        in_balance,
        'in_balance_total':  in_balance_total,
        'orgs':           orgs,
        'blocks':         blocks,
        'filter_org':     org_id,
        'filter_block':   block_id,
        'filter_status':  status,
        'filter_q':       q,
    }
    return render(request, 'vehicles/vehicle_list.html', context)


# ── Import ────────────────────────────────────────────────────────────────────

@vehicles_write_required
def vehicle_import(request):
    orgs   = list(Organization.objects.order_by('name'))
    blocks = list(Block.objects.select_related('residential_complex').order_by(
        'residential_complex__name', 'name'
    ))

    if request.method == 'POST':
        org_id = request.POST.get('organization')
        f = request.FILES.get('file')
        if not f or not org_id:
            messages.error(request, 'Выберите компанию и загрузите файл.')
            return render(request, 'vehicles/vehicle_import.html', {'orgs': orgs, 'blocks': blocks})

        try:
            import tempfile, os
            suffix = os.path.splitext(f.name)[1]
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                for chunk in f.chunks():
                    tmp.write(chunk)
                tmp_path = tmp.name

            rows = parse_vehicles_excel(tmp_path)
            os.unlink(tmp_path)

            org = Organization.objects.get(pk=org_id)
            bmap = _block_map(blocks)

            to_create = []
            for row in rows:
                to_create.append(VehicleTransaction(
                    organization=org,
                    date=row['date'],
                    vehicle_name=row['vehicle_name'],
                    source_block=_match_block(row['source_text'], bmap),
                    source_text=row['source_text'],
                    amount_in=row['amount_in'],
                    amount_out=row['amount_out'],
                    counterparty=row['counterparty'],
                    target_block=_match_block(row['target_text'], bmap),
                    target_text=row['target_text'],
                    purpose=row['purpose'],
                    source_file=f.name,
                    created_by=request.user,
                ))

            created = VehicleTransaction.objects.bulk_create(to_create)
            VehicleLog.objects.bulk_create([
                VehicleLog(transaction=t if t.pk else None, vehicle_name=t.vehicle_name, action='import',
                           changes=f'Файл: {f.name}', user=request.user)
                for t in created
            ])
            messages.success(request, f'Импортировано {len(to_create)} операций из «{f.name}».')
            return redirect('vehicle_list')

        except Exception as e:
            messages.error(request, f'Ошибка чтения файла: {e}')

    return render(request, 'vehicles/vehicle_import.html', {'orgs': orgs, 'blocks': blocks})


# ── Create / Edit / Delete ────────────────────────────────────────────────────

@vehicles_write_required
def vehicle_create(request):
    orgs   = list(Organization.objects.order_by('name'))
    blocks = list(Block.objects.select_related('residential_complex').order_by(
        'residential_complex__name', 'name'
    ))
    if request.method == 'POST':
        try:
            p = request.POST
            obj = VehicleTransaction.objects.create(
                organization_id = p.get('organization') or None,
                date            = p['date'],
                vehicle_name    = p['vehicle_name'].strip(),
                vin             = p.get('vin', '').strip().upper(),
                source_block_id = p.get('source_block') or None,
                source_text     = p.get('source_text', '').strip(),
                amount_in       = Decimal(p.get('amount_in', '0') or '0'),
                amount_out      = Decimal(p.get('amount_out', '0') or '0'),
                counterparty    = p.get('counterparty', '').strip(),
                target_block_id = p.get('target_block') or None,
                target_text     = p.get('target_text', '').strip(),
                purpose         = p.get('purpose', '').strip(),
                is_sold         = 'is_sold' in p,
                notes           = p.get('notes', '').strip(),
                created_by      = request.user,
            )
            if request.FILES.get('image'):
                obj.image = request.FILES['image']
            if request.FILES.get('image_passport'):
                obj.image_passport = request.FILES['image_passport']
            if request.FILES.get('image') or request.FILES.get('image_passport'):
                obj.save(update_fields=['image', 'image_passport'])
            _log(obj, 'create', request.user)
            messages.success(request, 'Операция добавлена.')
            return redirect('vehicle_list')
        except Exception as e:
            messages.error(request, f'Ошибка: {e}')
    return render(request, 'vehicles/vehicle_form.html', {
        'orgs': orgs, 'blocks': blocks, 'title': 'Добавить операцию',
    })


@vehicles_write_required
def vehicle_edit(request, pk):
    obj    = get_object_or_404(VehicleTransaction, pk=pk)
    orgs   = list(Organization.objects.order_by('name'))
    blocks = list(Block.objects.select_related('residential_complex').order_by(
        'residential_complex__name', 'name'
    ))
    if request.method == 'POST':
        try:
            before = _snapshot(obj)
            p = request.POST
            obj.organization_id = p.get('organization') or None
            obj.date            = p['date']
            obj.vehicle_name    = p['vehicle_name'].strip()
            obj.vin             = p.get('vin', '').strip().upper()
            obj.source_block_id = p.get('source_block') or None
            obj.source_text     = p.get('source_text', '').strip()
            obj.amount_in       = Decimal(p.get('amount_in', '0') or '0')
            obj.amount_out      = Decimal(p.get('amount_out', '0') or '0')
            obj.counterparty    = p.get('counterparty', '').strip()
            obj.target_block_id = p.get('target_block') or None
            obj.target_text     = p.get('target_text', '').strip()
            obj.purpose         = p.get('purpose', '').strip()
            obj.is_sold         = 'is_sold' in p
            obj.notes           = p.get('notes', '').strip()
            if request.FILES.get('image'):
                obj.image = request.FILES['image']
            elif p.get('image_clear'):
                obj.image = None
            if request.FILES.get('image_passport'):
                obj.image_passport = request.FILES['image_passport']
            elif p.get('image_passport_clear'):
                obj.image_passport = None
            obj = _refresh_relations(obj)
            changes = _diff(before, obj)
            if changes:
                obj.updated_at, obj.updated_by = timezone.now(), request.user
            obj.save()
            if changes:
                _log(obj, 'update', request.user, changes)
            messages.success(request, 'Операция обновлена.' if changes else 'Изменений нет.')
            return redirect('vehicle_list')
        except Exception as e:
            messages.error(request, f'Ошибка: {e}')
    return render(request, 'vehicles/vehicle_form.html', {
        'orgs': orgs, 'blocks': blocks, 'obj': obj, 'title': 'Редактировать операцию',
    })


@vehicles_write_required
def vehicle_toggle_sold(request, pk):
    obj = get_object_or_404(VehicleTransaction, pk=pk)
    if request.method == 'POST':
        obj.is_sold = not obj.is_sold
        obj.updated_at, obj.updated_by = timezone.now(), request.user
        obj.save(update_fields=['is_sold', 'updated_at', 'updated_by'])
        _log(obj, 'sold', request.user, f"Продана: {'нет → да' if obj.is_sold else 'да → нет'}")
    next_url = request.POST.get('next') or request.META.get('HTTP_REFERER') or 'vehicle_list'
    return redirect(next_url)


@vehicles_write_required
def vehicle_delete(request, pk):
    obj = get_object_or_404(VehicleTransaction, pk=pk)
    if request.method == 'POST':
        _log(obj, 'delete', request.user)
        obj.delete()
        messages.success(request, 'Операция удалена.')
        return redirect('vehicle_list')
    return render(request, 'vehicles/vehicle_confirm_delete.html', {'obj': obj})


def _refresh_relations(obj):
    """После смены *_id подтягиваем связанные объекты, чтобы в историю попали названия, а не старые значения."""
    for f in ('organization', 'source_block', 'target_block'):
        if f in obj._state.fields_cache:
            del obj._state.fields_cache[f]
    return obj


# ── History ───────────────────────────────────────────────────────────────────

@vehicles_access_required
def vehicle_history(request, pk=None):
    logs = VehicleLog.objects.select_related('user', 'transaction')
    obj = None
    if pk is not None:
        obj = get_object_or_404(VehicleTransaction, pk=pk)
        logs = logs.filter(transaction=obj)
    user_id = request.GET.get('user')
    if user_id:
        logs = logs.filter(user_id=user_id)
    from django.contrib.auth.models import User
    users = User.objects.filter(pk__in=VehicleLog.objects.values('user_id')).order_by('username')
    return render(request, 'vehicles/vehicle_history.html', {
        'logs': logs[:500], 'obj': obj, 'users': users, 'filter_user': user_id or '',
    })


# ── Excel report ──────────────────────────────────────────────────────────────

@vehicles_access_required
def vehicle_export_excel(request):
    from django.http import HttpResponse
    from .excel_report import build_report

    qs, org_id, block_id, status, q = _filtered_qs(request)
    transactions = list(qs.order_by('date', 'created_at'))

    parts = []
    if org_id:
        parts.append(f'компания: {Organization.objects.filter(pk=org_id).values_list("name", flat=True).first() or org_id}')
    if block_id:
        b = Block.objects.select_related('residential_complex').filter(pk=block_id).first()
        parts.append(f'объект: {b.residential_complex.name} / Блок {b.name}' if b else f'блок {block_id}')
    if status:
        parts.append({'available': 'в наличии', 'sold': 'проданные'}.get(status, status))
    if q:
        parts.append(f'поиск «{q}»')

    data = build_report(transactions, ', '.join(parts) or 'нет (все операции)', request.user,
                        request.build_absolute_uri)
    resp = HttpResponse(data, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    resp['Content-Disposition'] = f'attachment; filename="sklad_avto_{timezone.localtime():%Y-%m-%d_%H%M}.xlsx"'
    return resp
