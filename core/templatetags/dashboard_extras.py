from collections import defaultdict
from django import template
from django.utils import timezone
from datetime import timedelta
from core.models import Mezzo
from django.db.models import Q

register = template.Library()

@register.filter
def multiply_80(value):
    """Moltiplica il valore per 80 (pixel per ora nel calendario)."""
    try:
        return int(value) * 80
    except (TypeError, ValueError):
        return 0

@register.filter
def format_hhmm(value):
    """Formatta ore decimali in stringa H:MM (es. 1.57 -> 1:34, 8.0 -> 8:00)."""
    from core.utils_ore import format_ore_hhmm
    return format_ore_hhmm(value)

@register.filter
def format_ore_estese_tag(value):
    """Formatta ore decimali in stringa estesa (es. 1.57 -> 1h34', 8.0 -> 8h)."""
    from core.utils_ore import format_ore_estese
    return format_ore_estese(value)

@register.simple_tag
def unread_chat_count():
    from core.models import MessaggioChat
    return MessaggioChat.objects.filter(direzione='IN', letto=False).count()

@register.simple_tag
def unread_chat_badge():
    from core.models import MessaggioChat
    from django.utils.safestring import mark_safe
    count = MessaggioChat.objects.filter(direzione='IN', letto=False).count()
    if not count:
        return ''
    return mark_safe(
        f'<span style="position:absolute;top:8px;right:8px;background:#e74c3c;color:white;'
        f'border-radius:50%;min-width:20px;height:20px;font-size:12px;font-weight:bold;'
        f'display:inline-flex;align-items:center;justify-content:center;padding:0 5px">'
        f'{count}</span>'
    )

@register.simple_tag
def unread_chat_count():
    from core.models import MessaggioChat
    return MessaggioChat.objects.filter(direzione='IN', letto=False).count()

@register.inclusion_tag('admin/widgets/expiring_vehicles_widget.html')
def expiring_vehicles_widget():
    today = timezone.now().date()
    threshold = today + timedelta(days=45)
    
    # Filtriamo mezzi con scadenze nel range o già scadute (e non nulle)
    # Scadute: data < today
    # In scadenza: today <= data <= threshold
    
    # Polizza
    expiring_polizza = Q(scadenza_polizza__isnull=False) & Q(scadenza_polizza__lte=threshold)
    # Revisione
    expiring_revisione = Q(scadenza_revisione__isnull=False) & Q(scadenza_revisione__lte=threshold)
    # Permesso Città Alta (Bergamo)
    expiring_permesso_ca = Q(scadenza_permesso_citta_alta__isnull=False) & Q(scadenza_permesso_citta_alta__lte=threshold)
    
    veicoli = Mezzo.objects.filter(expiring_polizza | expiring_revisione | expiring_permesso_ca).distinct()
    
    processed_vehicles = []
    for mezzo in veicoli:
        alerts = []
        # Check Polizza
        if mezzo.scadenza_polizza:
            if mezzo.scadenza_polizza < today:
                alerts.append({'type': 'Polizza', 'date': mezzo.scadenza_polizza, 'status': 'SCADUTA', 'color': 'red'})
            elif mezzo.scadenza_polizza <= threshold:
                days = (mezzo.scadenza_polizza - today).days
                alerts.append({'type': 'Polizza', 'date': mezzo.scadenza_polizza, 'status': f'Scade tra {days} gg', 'color': 'orange'})
                
        # Check Revisione
        if mezzo.scadenza_revisione:
            if mezzo.scadenza_revisione < today:
                alerts.append({'type': 'Revisione', 'date': mezzo.scadenza_revisione, 'status': 'SCADUTO', 'color': 'red'})
            elif mezzo.scadenza_revisione <= threshold:
                days = (mezzo.scadenza_revisione - today).days
                alerts.append({'type': 'Revisione', 'date': mezzo.scadenza_revisione, 'status': f'Scade tra {days} gg', 'color': 'orange'})

        # Check Permesso Città Alta (Bergamo)
        if mezzo.scadenza_permesso_citta_alta:
            if mezzo.scadenza_permesso_citta_alta < today:
                alerts.append({'type': 'Permesso Città Alta (BG)', 'date': mezzo.scadenza_permesso_citta_alta, 'status': 'SCADUTO', 'color': 'red'})
            elif mezzo.scadenza_permesso_citta_alta <= threshold:
                days = (mezzo.scadenza_permesso_citta_alta - today).days
                alerts.append({'type': 'Permesso Città Alta (BG)', 'date': mezzo.scadenza_permesso_citta_alta, 'status': f'Scade tra {days} gg', 'color': 'orange'})
        
        # Filtra solo quelli rilevanti (potrebbe averne una ok e una scaduta, mostriamo solo alerts)
        relevant_alerts = [a for a in alerts if a['date'] <= threshold]
        
        if relevant_alerts:
            processed_vehicles.append({
                'obj': mezzo,
                'alerts': relevant_alerts
            })
    # Ordina per scadenza più vicina
    processed_vehicles.sort(key=lambda v: min(a['date'] for a in v['alerts']))
    # Flag: ci sono scadenze nei prossimi 7 giorni o già scadute?
    threshold_7 = today + timedelta(days=7)
    has_urgent_7days = any(
        any(a['date'] <= threshold_7 for a in v['alerts'])
        for v in processed_vehicles
    )
    total_alerts = sum(len(v['alerts']) for v in processed_vehicles)
    return {
        'vehicles': processed_vehicles,
        'has_urgent_7days': has_urgent_7days,
        'total_alerts': total_alerts,
    }

@register.inclusion_tag('admin/widgets/expiring_medical_visits_widget.html')
def expiring_medical_visits_widget():
    from core.models import Dipendente
    today = timezone.now().date()
    threshold = today + timedelta(days=20)

    dipendenti = Dipendente.objects.exclude(stato='INATTIVO').filter(
        data_ultima_visita_medica__isnull=False,
        data_ultima_visita_medica__lte=threshold
    ).order_by('data_ultima_visita_medica', 'cognome', 'nome')

    medical_visits = []
    for dip in dipendenti:
        scadenza = dip.data_ultima_visita_medica
        if scadenza < today:
            status = 'SCADUTA'
            is_expired = True
        else:
            days = (scadenza - today).days
            status = 'Scade OGGI' if days == 0 else f'Scade tra {days} gg'
            is_expired = False

        medical_visits.append({
            'obj': dip,
            'date': scadenza,
            'status': status,
            'is_expired': is_expired,
        })

    return {
        'medical_visits': medical_visits,
        'has_urgent': bool(medical_visits),
    }

@register.inclusion_tag('admin/widgets/expiring_training_courses_widget.html')
def expiring_training_courses_widget():
    from core.models import CorsoDipendente
    today = timezone.now().date()
    threshold = today + timedelta(days=20)

    training_courses = []
    try:
        corsi_qs = CorsoDipendente.objects.exclude(
            dipendente__stato='INATTIVO'
        ).filter(
            data_scadenza__isnull=False,
            data_scadenza__lte=threshold
        ).select_related('dipendente', 'corso').order_by(
            'data_scadenza', 'dipendente__cognome', 'dipendente__nome', 'corso__ordine'
        )

        for item in corsi_qs:
            scadenza = item.data_scadenza
            if scadenza < today:
                status = 'SCADUTO'
                is_expired = True
            else:
                days = (scadenza - today).days
                status = 'Scade OGGI' if days == 0 else f'Scade tra {days} gg'
                is_expired = False

            training_courses.append({
                'obj': item,
                'dipendente': item.dipendente,
                'corso': item.corso,
                'stato': item.stato,
                'date': scadenza,
                'status': status,
                'is_expired': is_expired,
            })
    except Exception:
        training_courses = []

    return {
        'training_courses': training_courses,
        'has_urgent': bool(training_courses),
    }

@register.inclusion_tag('admin/widgets/upcoming_birthdays_widget.html')
def upcoming_birthdays_widget():
    from core.models import Dipendente, Cliente
    today = timezone.now().date()
    threshold = today + timedelta(days=20)
    
    def get_upcoming(objects, date_field):
        upcoming_list = []
        for obj in objects:
            bday = getattr(obj, date_field)
            if not bday: continue
            
            # Next birthday for this year
            try:
                next_bday = bday.replace(year=today.year)
            except ValueError:
                next_bday = bday.replace(year=today.year, month=2, day=28)
            
            # If passed this year, check next year
            if next_bday < today:
                try:
                    next_bday = bday.replace(year=today.year + 1)
                except ValueError:
                    next_bday = bday.replace(year=today.year + 1, month=2, day=28)
                
            if today <= next_bday <= threshold:
                days_until = (next_bday - today).days
                upcoming_list.append({
                    'obj': obj,
                    'date': next_bday,
                    'days_until': days_until,
                    'is_today': days_until == 0
                })
        return upcoming_list

    # Employees
    dipendenti = Dipendente.objects.filter(stato='ATTIVO', data_nascita__isnull=False)
    employees_birthdays = get_upcoming(dipendenti, 'data_nascita')
    employees_birthdays.sort(key=lambda x: x['days_until'])
    
    # Clients
    clienti = Cliente.objects.filter(referente_data_nascita__isnull=False)
    clients_birthdays = get_upcoming(clienti, 'referente_data_nascita')
    clients_birthdays.sort(key=lambda x: x['days_until'])
    
    # Flag: ci sono compleanni nei prossimi 7 giorni?
    all_bdays = employees_birthdays + clients_birthdays
    has_urgent_7days = any(b['days_until'] <= 7 for b in all_bdays)
    has_today = any(b['is_today'] for b in all_bdays)
    return {
        'employees_birthdays': employees_birthdays,
        'clients_birthdays': clients_birthdays,
        'has_birthdays': bool(all_bdays),
        'has_urgent_7days': has_urgent_7days,
        'has_today': has_today,
        'total_birthdays': len(all_bdays),
    }



@register.inclusion_tag('admin/widgets/weekly_schedule_widget.html', takes_context=True)
def weekly_schedule_widget(context):
    import calendar
    import json
    from datetime import date as _date, datetime as _dt
    from core.models import Cliente, Turno, Squadra, AssegnazioneTurno

    request = context.get('request')
    today = timezone.now().date()
    current_monday = today - timedelta(days=today.weekday())

    week_offset = 0
    if request:
        week_date_str = (request.GET.get('week_date') or '').strip()
        if week_date_str:
            try:
                target_d = _dt.strptime(week_date_str, '%Y-%m-%d').date()
                target_monday = target_d - timedelta(days=target_d.weekday())
                week_offset = (target_monday - current_monday).days // 7
            except (ValueError, TypeError):
                week_offset = 0
        else:
            try:
                week_offset = int(request.GET.get('week', 0))
            except (ValueError, TypeError, AttributeError):
                week_offset = 0

    # Filtro squadra
    squadra_filter = request.GET.get('squadra', '') if request else ''

    # Lista squadre per il dropdown (con attributo selected pre-calcolato)
    squadre_raw = Squadra.objects.all().order_by('nome')
    squadre = []
    for sq in squadre_raw:
        squadre.append({
            'id': sq.id,
            'nome': sq.nome,
            'selected': 'selected' if str(sq.id) == squadra_filter else '',
        })

    # Calculate start of the week (Monday)
    start_of_week = current_monday + timedelta(weeks=week_offset)

    # Generate 7 days from Monday
    dates = [start_of_week + timedelta(days=i) for i in range(7)]

    DAYS_MAP = {
        0: 'LUNEDÌ', 1: 'MARTEDÌ', 2: 'MERCOLEDÌ', 3: 'GIOVEDÌ', 4: 'VENERDÌ', 5: 'SABATO', 6: 'DOMENICA'
    }
    MONTHS_MAP = {
        1: 'Gen', 2: 'Feb', 3: 'Mar', 4: 'Apr', 5: 'Mag', 6: 'Giu', 7: 'Lug', 8: 'Ago', 9: 'Set', 10: 'Ott', 11: 'Nov', 12: 'Dic'
    }
    MONTHS_FULL_MAP = {
        1: 'Gennaio', 2: 'Febbraio', 3: 'Marzo', 4: 'Aprile', 5: 'Maggio', 6: 'Giugno',
        7: 'Luglio', 8: 'Agosto', 9: 'Settembre', 10: 'Ottobre', 11: 'Novembre', 12: 'Dicembre'
    }

    # Determina il mese di riferimento attivo (da parametro ?cal_month=YYYY-MM oppure giovedì della settimana visualizzata)
    ref_thursday = start_of_week + timedelta(days=3)
    active_month_key = f"{ref_thursday.year:04d}-{ref_thursday.month:02d}"
    req_cal_month = (request.GET.get('cal_month') or '').strip() if request else ''
    if req_cal_month and len(req_cal_month) == 7 and req_cal_month[4] == '-':
        try:
            _y, _m = int(req_cal_month[:4]), int(req_cal_month[5:7])
            if 1 <= _m <= 12:
                # Verifica che la settimana corrente tocchi effettivamente questo mese, altrimenti usa ref_thursday
                _m_first = _date(_y, _m, 1)
                _m_last = _date(_y, _m, calendar.monthrange(_y, _m)[1])
                if start_of_week <= _m_last and dates[-1] >= _m_first:
                    active_month_key = f"{_y:04d}-{_m:02d}"
        except (ValueError, TypeError):
            pass

    min_year = min(today.year - 1, start_of_week.year)
    max_year = max(today.year + 1, start_of_week.year + 1)

    calendar_months = []
    active_month_weeks = []
    active_month_label = f"{MONTHS_FULL_MAP[ref_thursday.month]} {ref_thursday.year}"

    for y in range(min_year, max_year + 1):
        for m in range(1, 13):
            m_key = f"{y:04d}-{m:02d}"
            m_label = f"{MONTHS_FULL_MAP[m]} {y}"
            m_first = _date(y, m, 1)
            m_last = _date(y, m, calendar.monthrange(y, m)[1])

            w_mon = m_first - timedelta(days=m_first.weekday())
            m_weeks = []
            while w_mon <= m_last:
                w_sun = w_mon + timedelta(days=6)
                w_off = (w_mon - current_monday).days // 7
                w_lbl = f"{w_mon.day:02d} {MONTHS_MAP[w_mon.month]} - {w_sun.day:02d} {MONTHS_MAP[w_sun.month]}"
                if w_off == 0:
                    w_lbl += " (Oggi)"
                w_item = {
                    'week_offset': w_off,
                    'label': w_lbl,
                    'short_label': f"{w_mon.day:02d} {MONTHS_MAP[w_mon.month]} – {w_sun.day:02d} {MONTHS_MAP[w_sun.month]}",
                    'is_selected': w_off == week_offset,
                    'selected': 'selected' if w_off == week_offset else '',
                    'is_current': w_off == 0,
                    'days': [
                        {
                            'num': (w_mon + timedelta(days=di)).day,
                            'in_month': (w_mon + timedelta(days=di)).month == m,
                            'is_today': (w_mon + timedelta(days=di)) == today,
                        }
                        for di in range(7)
                    ],
                }
                m_weeks.append(w_item)
                w_mon += timedelta(days=7)

            is_sel_month = (m_key == active_month_key)
            if is_sel_month:
                active_month_weeks = m_weeks
                active_month_label = m_label

            calendar_months.append({
                'key': m_key,
                'year': y,
                'month': m,
                'label': m_label,
                'selected': 'selected' if is_sel_month else '',
                'is_selected': is_sel_month,
                'weeks': m_weeks,
            })

    calendar_months_json = json.dumps(calendar_months)

    # Colori per squadre
    COLORS = ['#0277bd', '#2e7d32', '#c62828', '#f57c00', '#6a1b9a', '#00838f', '#ad1457', '#4e342e']
    squadra_colors = {}
    color_idx = 0

    # OTTIMIZZAZIONE: Caricamento in 3 passaggi con prefetch per azzerare le N+1 query
    from core.models import Turno, AssegnazioneTurno, TimeTracking
    shifts_qs_all = list(Turno.objects.filter(
        data__in=dates
    ).select_related(
        'squadra', 'squadra__caposquadra', 'mezzo'
    ).prefetch_related(
        'squadra__componenti'
    ).order_by('data', 'squadra__nome'))

    if squadra_filter:
        shifts_qs_all = [s for s in shifts_qs_all if str(s.squadra_id) == squadra_filter]

    shift_ids = [s.id for s in shifts_qs_all]

    # Carica assegnazioni con query diretta per ID turno e prefetch di dipendenti_esclusi
    all_assigns = list(AssegnazioneTurno.objects.filter(
        turno_id__in=shift_ids
    ).select_related('cliente', 'turno__squadra').prefetch_related('dipendenti_esclusi'))

    # Mappa assegnazioni per turno
    assigns_per_shift = defaultdict(list)
    for a in all_assigns:
        assigns_per_shift[a.turno_id].append(a)

    # Cache membri squadra in memoria per evitare query N+1
    squadra_members_cache = {}
    for shift in shifts_qs_all:
        sq_id = shift.squadra_id
        if sq_id and sq_id not in squadra_members_cache and shift.squadra:
            members = []
            if shift.squadra.caposquadra:
                members.append(shift.squadra.caposquadra)
            capo_pk = shift.squadra.caposquadra.pk if shift.squadra.caposquadra else None
            for c in shift.squadra.componenti.all():
                if c.pk != capo_pk and c not in members:
                    members.append(c)
            squadra_members_cache[sq_id] = members

    # RILEVAMENTO SOVRAPPOSIZIONI
    overlaps = []
    per_day_squadra = defaultdict(list)
    for a in all_assigns:
        if a.turno and a.turno.squadra and a.orario_inizio_previsto and a.orario_fine_previsto:
            per_day_squadra[(a.turno.data, a.turno.squadra.id)].append(a)

    for key, assigns in per_day_squadra.items():
        for i in range(len(assigns)):
            for j in range(i + 1, len(assigns)):
                a1, a2 = assigns[i], assigns[j]
                if a1.orario_inizio_previsto < a2.orario_fine_previsto and a2.orario_inizio_previsto < a1.orario_fine_previsto:
                    overlaps.append({
                        'data': key[0].strftime('%d/%m'),
                        'squadra': a1.turno.squadra.nome,
                        'c1': str(a1.cliente),
                        'c2': str(a2.cliente),
                        'orario': f"{a1.orario_inizio_previsto.strftime('%H:%M')}-{a1.orario_fine_previsto.strftime('%H:%M')} vs {a2.orario_inizio_previsto.strftime('%H:%M')}-{a2.orario_fine_previsto.strftime('%H:%M')}"
                    })

    # Pre-carica TimeTracking via ID assegnazione
    assign_ids = [a.id for a in all_assigns]
    all_tt = TimeTracking.objects.filter(assegnazione_id__in=assign_ids).select_related('dipendente')
    tt_map = defaultdict(list)
    for tt_obj in all_tt:
        tt_map[tt_obj.assegnazione_id].append(tt_obj)

    # Pre-carica ASSENZE per la settimana
    from core.models import Assenza, RichiestaSostituzione
    assenze_qs = Assenza.objects.filter(
        data_inizio__lte=dates[-1],
        data_fine__gte=dates[0]
    ).exclude(stato_approvazione='RIFIUTATA').select_related('dipendente')

    assenze_by_dip_date = defaultdict(list)
    for ass in assenze_qs:
        if not ass.data_inizio or not ass.data_fine:
            continue
        start_d = max(ass.data_inizio, dates[0])
        end_d = min(ass.data_fine, dates[-1])
        curr_d = start_d
        while curr_d <= end_d:
            assenze_by_dip_date[(ass.dipendente_id, curr_d)].append(ass)
            curr_d += timedelta(days=1)

    sostituzioni_qs = RichiestaSostituzione.objects.filter(
        assegnazione_originale__turno_id__in=shift_ids,
        stato__in=['ACCETTATA', 'COMPLETATA', 'APPROVATA_RA']
    ).select_related('sostituto', 'assegnazione_originale')
    sostituzioni_by_turno = defaultdict(list)
    for sost in sostituzioni_qs:
        if sost.assegnazione_originale and sost.assegnazione_originale.turno_id:
            sostituzioni_by_turno[sost.assegnazione_originale.turno_id].append(sost)

    # Pre-carica SOSPENSIONI FESTIVITÀ CLIENTI per la settimana
    from core.models import SospensioneFestivitaCliente
    from core.utils_festivita import get_festivita, is_giorno_festivo
    sospensioni_settimana = list(
        SospensioneFestivitaCliente.objects.filter(
            attiva=True,
            data_inizio__lte=dates[-1],
            data_fine__gte=dates[0]
        ).select_related('cliente')
    )
    sospensioni_by_cli_date = {}
    for sosp in sospensioni_settimana:
        s_curr = max(sosp.data_inizio, dates[0])
        s_end = min(sosp.data_fine, dates[-1])
        while s_curr <= s_end:
            sospensioni_by_cli_date[(sosp.cliente_id, s_curr)] = sosp
            s_curr += timedelta(days=1)

    # Raggruppa turni per data
    turni_per_data = defaultdict(list)
    for shift in shifts_qs_all:
        turni_per_data[shift.data].append(shift)

    schedule = []
    for d in dates:
        festivo_info = get_festivita(d)
        is_festivo_day = bool(festivo_info)
        day_data = {
            'date_obj': d,
            'day_name': DAYS_MAP[d.weekday()],
            'day_date': f"{d.day:02d} {MONTHS_MAP[d.month]}",
            'iso_date': d.isoformat(),
            'is_today': d == today,
            'is_festivo': is_festivo_day,
            'festivo_nome': festivo_info['nome'] if festivo_info else '',
            'festivo_tipo': festivo_info['tipo'] if festivo_info else '',
            'festivo_desc': festivo_info['descrizione'] if festivo_info else '',
            'shifts': [],
            'events': []
        }

        for shift in turni_per_data.get(d, []):
            sq_id = shift.squadra.id if shift.squadra else f"hist_{shift.nome_squadra}"
            sq_nome = shift.squadra.nome if shift.squadra else shift.nome_squadra
            if sq_id not in squadra_colors:
                squadra_colors[sq_id] = COLORS[color_idx % len(COLORS)]
                color_idx += 1

            assignments_data = []
            STATO_COLORS = {
                'green': '#27ae60', 'yellow': '#f39c12',
                'red': '#e74c3c',   'white':  '#bdc3c7',
                'purple': '#8e44ad',
                'festivo_warning': '#ea580c',
                'festivo_info': '#f97316',
                'suspended': '#64748b',
            }
            HOUR_PX = 80
            grid_start_min = 4 * 60

            # Componenti squadra (da cache in memoria)
            squadra_members = list(squadra_members_cache.get(shift.squadra_id, [])) if shift.squadra_id else []

            # Filtra solo assegnazioni con orari previsti non nulli
            valid_assigns = [
                a for a in assigns_per_shift.get(shift.id, [])
                if a.orario_inizio_previsto is not None and a.orario_fine_previsto is not None
            ]
            for assign in sorted(valid_assigns, key=lambda a: a.orario_inizio_previsto):
                start = assign.orario_inizio_previsto.strftime('%H:%M')
                end   = assign.orario_fine_previsto.strftime('%H:%M')

                tt_list = tt_map.get(assign.id, [])
                tt = tt_list[0] if tt_list else None

                esclusi_pks = {m.pk for m in assign.dipendenti_esclusi.all()}
                active_squadra = [m for m in squadra_members if m.pk not in esclusi_pks]
                active_pks = {m.pk for m in active_squadra}
                for tt_item in tt_list:
                    if tt_item.dipendente and tt_item.dipendente.pk not in esclusi_pks and tt_item.dipendente.pk not in active_pks:
                        active_squadra.append(tt_item.dipendente)
                        active_pks.add(tt_item.dipendente.pk)

                # Rileva assenze per i componenti di questo turno in data d
                comp_assenti = []
                for m in active_squadra:
                    ass_list = assenze_by_dip_date.get((m.pk, d), [])
                    if ass_list:
                        a_obj = ass_list[0]
                        comp_assenti.append({
                            'dipendente_id': m.pk,
                            'nome': f"{m.cognome} {m.nome}",
                            'tipo': a_obj.tipo,
                            'tipo_display': a_obj.get_tipo_display()
                        })

                has_sostituti = bool(sostituzioni_by_turno.get(shift.id))

                def _fmt_ore(ore_float):
                    """Converte 7.5 → '7h30'' | 7.0 → '7h' | 0.5 → '30'"""
                    if ore_float is None:
                        return '—'
                    try:
                        h = int(ore_float)
                        m = int(round((ore_float - h) * 60))
                        if h and m:
                            return f"{h}h{m:02d}'"
                        elif h:
                            return f"{h}h"
                        else:
                            return f"{m}'"
                    except (TypeError, ValueError):
                        return '—'

                durata_tot = max((float(t.durata_ore) for t in tt_list if t.durata_ore), default=0) if tt_list else (float(tt.durata_ore) if tt and tt.durata_ore else 0)
                is_all_val = all(t.is_validated for t in tt_list) if tt_list else (tt.is_validated if tt else False)
                has_hours = bool(tt_list and any(t.ore_dichiarate or t.check_out for t in tt_list)) or bool(durata_tot > 0)

                tt_notes_raw = []
                tt_notes_dettaglio = []
                for t in tt_list:
                    n_txt = (t.note or '').strip()
                    if n_txt:
                        if n_txt not in tt_notes_raw:
                            tt_notes_raw.append(n_txt)
                        dip_lbl = f"{t.dipendente.cognome} {t.dipendente.nome[:1]}." if t.dipendente else ""
                        det_str = f"{dip_lbl}: {n_txt}" if (dip_lbl and len(tt_list) > 1) else n_txt
                        if det_str not in tt_notes_dettaglio:
                            tt_notes_dettaglio.append(det_str)
                note_dipendente_str = " | ".join(tt_notes_raw)
                note_dipendente_dettaglio_str = " • ".join(tt_notes_dettaglio)

                # Controllo sospensione festività comunicata dal cliente
                sosp_cli_match = sospensioni_by_cli_date.get((assign.cliente_id, d))
                is_sospeso_turno = bool(assign.is_sospeso or sosp_cli_match)
                motivo_sosp_turno = assign.motivo_sospensione or (sosp_cli_match.motivo if sosp_cli_match else '')

                sh_m = assign.orario_inizio_previsto.hour * 60 + assign.orario_inizio_previsto.minute
                eh_m = assign.orario_fine_previsto.hour * 60 + assign.orario_fine_previsto.minute
                dur_min = max(eh_m - sh_m, 0)
                durata_prevista_float = float(assign.ore_previste_contratto) if (assign.ore_previste_contratto and assign.ore_previste_contratto > 0) else (dur_min / 60.0)

                # 1. CASO TURNO SOSPESO PER FESTIVITÀ COMUNICATA DAL CLIENTE
                if is_sospeso_turno:
                    ore_stato = 'suspended'
                    ore_label = '⏸️ Sospeso'
                # 2. TUTTI I COMPONENTI IN ASSENZA
                elif comp_assenti and len(comp_assenti) >= len(active_squadra) and not (has_hours or has_sostituti):
                    ore_stato = 'purple'
                    t_ass = comp_assenti[0]['tipo']
                    if t_ass == 'MALATTIA':
                        ore_label = '🏥 Malattia'
                    elif t_ass == 'FERIE':
                        ore_label = '🏖️ Ferie'
                    else:
                        ore_label = f"📝 {comp_assenti[0]['tipo_display']}"
                # 3. GIORNO FESTIVO NAZIONALE O LOCALE (BREMBATE DI SOPRA)
                # Requisito: evidenziare i turni senza validarli anche se il dipendente ha inserito ore uguali a quelle previste!
                elif is_festivo_day:
                    if tt_list and is_all_val and durata_tot > 0:
                        # Se è stato convalidato esplicitamente dall'amministratore
                        ore_stato = 'festivo_warning'
                        ore_label = '🎉 ' + _fmt_ore(durata_tot) + ' ✓'
                    elif tt_list and has_hours:
                        # Ha inserito ore (anche se durata_tot == durata_prevista): NON auto-validare, evidenzia festivo!
                        ore_stato = 'festivo_warning'
                        ore_label = '🎉 ' + _fmt_ore(durata_tot) + ' ⏳'
                    elif d < today:
                        ore_stato = 'festivo_warning'
                        ore_label = '🎉 Festivo !'
                    else:
                        ore_stato = 'festivo_info'
                        ore_label = '🎉 ' + (_fmt_ore(dur_min / 60) if dur_min else 'Festivo')
                # 4. GIORNO FERIALE STANDARD
                elif tt_list and is_all_val and durata_tot > 0:
                    ore_stato = 'green'
                    ore_label = _fmt_ore(durata_tot) + ' ✓'
                elif tt_list and has_hours:
                    ore_stato = 'yellow'
                    ore_label = _fmt_ore(durata_tot)
                elif d < today:
                    ore_stato = 'red'
                    ore_label = "!"
                else:
                    ore_stato = 'white'
                    ore_label = _fmt_ore(dur_min / 60) if dur_min else '—'

                badge_bg = STATO_COLORS.get(ore_stato, '#bdc3c7')
                badge_fg = '#fff' if ore_stato != 'white' else '#666'
                ore_badge_html = (
                    f'<span style="position:absolute;top:1px;right:1px;background:{badge_bg};color:{badge_fg};'
                    f'border-radius:8px;padding:0 4px;font-size:9px;font-weight:bold;line-height:16px;'
                    f'min-width:16px;text-align:center;z-index:3">{ore_label}</span>'
                )

                assignments_data.append({'cliente': assign.cliente, 'time_range': f"{start} - {end}"})

                sh = assign.orario_inizio_previsto.hour
                sm = assign.orario_inizio_previsto.minute
                eh = assign.orario_fine_previsto.hour
                em = assign.orario_fine_previsto.minute
                duration_min = max((eh * 60 + em) - (sh * 60 + sm), 1)

                start_total_min = sh * 60 + sm
                top_abs = int((start_total_min - grid_start_min) * HOUR_PX / 60)
                height  = max(int(duration_min * HOUR_PX / 60), 20)

                day_data['events'].append({
                    'assign_id':    assign.id,
                    'turno_id':     shift.id,
                    'cliente_nome': assign.cliente.ragione_sociale[:25],
                    'cliente_id':   assign.cliente.id,
                    'squadra_nome': sq_nome,
                    'squadra_id':   shift.squadra_id or '',
                    'start_hour':   sh,
                    'height':       height,
                    'top_abs':      top_abs,
                    'color':        squadra_colors[sq_id],
                    'time_range':   f"{start}-{end}",
                    'ora_inizio':   start,
                    'ora_fine':     end,
                    'ore_previste': assign.ore_previste_contratto or '',
                    'ore_dichiarate': float(durata_tot) if durata_tot else '',
                    'ore_dichiarate_fmt': _fmt_ore(durata_tot) if durata_tot else '',
                    'note':         assign.mansione_svolta or '',
                    'note_dipendente': note_dipendente_str,
                    'note_dipendente_dettaglio': note_dipendente_dettaglio_str,
                    'ore_stato':    ore_stato,
                    'ore_label':    ore_label,
                    'ore_badge_html': ore_badge_html,
                    'is_ricorrente': assign.programmazione_feriale_id is not None,
                    'has_assenza':  bool(comp_assenti),
                    'assenti_names': ", ".join([a['nome'] for a in comp_assenti]),
                    'is_festivo':   is_festivo_day,
                    'festivo_nome': festivo_info['nome'] if festivo_info else '',
                    'is_sospeso':   is_sospeso_turno,
                    'motivo_sospensione': motivo_sosp_turno,
                })

            capo = shift.squadra.caposquadra if shift.squadra else None
            day_data['shifts'].append({
                'squadra':     sq_nome,
                'squadra_id':  shift.squadra_id or '',
                'mezzo':       shift.mezzo.targa if shift.mezzo else 'N/D',
                'caposquadra': capo.cognome if capo else '?',
                'assignments': assignments_data,
            })

        schedule.append(day_data)
    
    # Range ore da visualizzare (04:00 - 23:00)
    grid_start = 4
    grid_end = 23
    hours_range = list(range(grid_start, grid_end))
    # Pre-calcola il top in pixel per ogni ora (evita filtri custom nel template)
    hours_with_top = [{'hour': h, 'top_px': (h - grid_start) * 80} for h in hours_range]
    total_height = (grid_end - grid_start) * 80
        
    clienti_dropdown = list(Cliente.objects.all().order_by('ragione_sociale').values('id', 'ragione_sociale'))

    return {
        'schedule': schedule,
        'hours_range': hours_range,
        'hours_with_top': hours_with_top,
        'grid_start': grid_start,
        'total_height': total_height,
        'overlaps': overlaps,
        'squadre': squadre,
        'squadra_filter': squadra_filter,
        'clienti_list': clienti_dropdown,
        'current_month_val': ref_thursday.month,
        'current_year_val': ref_thursday.year,
        'current_week_offset': week_offset,
        'prev_week_offset': week_offset - 1,
        'next_week_offset': week_offset + 1,
        'week_start': start_of_week,
        'week_end': dates[-1],
        'week_range': f"{start_of_week.day:02d} {MONTHS_MAP[start_of_week.month]} - {dates[-1].day:02d} {MONTHS_MAP[dates[-1].month]}",
        'calendar_months': calendar_months,
        'active_month_weeks': active_month_weeks,
        'active_month_key': active_month_key,
        'active_month_label': active_month_label,
        'calendar_months_json': calendar_months_json,
    }

@register.filter
def is_operational_model(model_name):
    return model_name in [
        'AssegnazioneTurno', 'Assenza', 'TimeTracking', 'Turno',
        'ProceduraAvviata', 'LottoBustePaga', 'CedolinoDipendente',
        'ConsegnaRichiestaMateriale', 'IspezioneQualitaCantiere', 'PreventivoCommerciale',
    ]

@register.filter
def is_resource_model(model_name):
    return model_name in [
        'Cliente', 'Dipendente', 'Mezzo', 'Qualifica', 'CorsoFormazione',
        'ModelloProcedura', 'Squadra', 'MessaggioProgrammato',
        'ProdottoMagazzino', 'DotazioneCantiere',
    ]

@register.filter
def can_view_model(model_name, sezioni_abilitate):
    if sezioni_abilitate is None:
        return True
    return f"mod_{model_name}" in sezioni_abilitate

@register.filter
def has_visible_operational_models(models_list, sezioni_abilitate):
    if not models_list:
        return False
    for m in models_list:
        obj_name = m.get('object_name') if isinstance(m, dict) else getattr(m, 'object_name', '')
        if is_operational_model(obj_name) and can_view_model(obj_name, sezioni_abilitate):
            return True
    return False

@register.filter
def has_visible_resource_models(models_list, sezioni_abilitate):
    if not models_list:
        return False
    for m in models_list:
        obj_name = m.get('object_name') if isinstance(m, dict) else getattr(m, 'object_name', '')
        if is_resource_model(obj_name) and can_view_model(obj_name, sezioni_abilitate):
            return True
    return False

@register.simple_tag(takes_context=True)
def active_procedures_badge(context):
    from core.models import ProceduraAvviata, AvvalloPassoProcedura
    from core.services import get_operatore_portale
    from django.utils.safestring import mark_safe
    try:
        request = context.get('request') if context else None
        operatore = get_operatore_portale(request)
        if not operatore:
            return ''

        mie_count = ProceduraAvviata.objects.filter(
            stato='IN_CORSO',
            dipendente=operatore,
        ).count()

        avvalli_miei = AvvalloPassoProcedura.objects.filter(
            dipendente=operatore,
            stato='IN_ATTESA',
            passo__procedura__stato='IN_CORSO',
        ).count()

        badges = []
        if avvalli_miei > 0:
            badges.append(
                f'<span style="background:#DC2626;color:white;border-radius:999px;min-width:22px;height:22px;'
                f'font-size:11px;font-weight:800;display:inline-flex;align-items:center;justify-content:center;'
                f'padding:0 8px;box-shadow:0 2px 6px rgba(220,38,38,0.35);" '
                f'title="Hai {avvalli_miei} passaggio/i da avvallare">'
                f'🔔 {avvalli_miei} da avvallare</span>'
            )
        if mie_count > 0:
            badges.append(
                f'<span style="background:#D97706;color:white;border-radius:50%;min-width:24px;height:24px;'
                f'font-size:12px;font-weight:800;display:inline-flex;align-items:center;justify-content:center;'
                f'padding:0 6px;box-shadow:0 2px 6px rgba(217,119,6,0.35);" '
                f'title="Procedure aperte di cui sei responsabile ({operatore.nome} {operatore.cognome})">'
                f'{mie_count}</span>'
            )

        if not badges:
            return ''

        return mark_safe(
            f'<div style="position:absolute;top:10px;right:10px;display:flex;gap:6px;align-items:center;">'
            f'{"".join(badges)}</div>'
        )
    except Exception:
        return ''


@register.inclusion_tag('admin/widgets/procedure_dashboard_alerts_widget.html', takes_context=True)
def procedure_dashboard_alerts_widget(context):
    from core.models import ProceduraAvviata, AvvalloPassoProcedura, PassoProceduraAvviata, RichiestaAvvalloOreExtra
    from core.services import get_operatore_portale, get_operatori_rapidi_portale
    from core.utils_ore import format_ore_hhmm
    try:
        request = context.get('request') if context else None
        operatore = get_operatore_portale(request)
        operatori_rapidi = get_operatori_rapidi_portale()

        # 1. Richieste di avvallo in attesa (per l'operatore corrente e generali in evidenza)
        tutti_avvalli_attesa = list(
            AvvalloPassoProcedura.objects.filter(
                stato='IN_ATTESA',
                passo__procedura__stato='IN_CORSO',
            )
            .select_related(
                'passo__procedura__dipendente',
                'passo__procedura__cliente',
                'passo__procedura__modello',
                'dipendente',
                'richiesto_da',
            )
            .order_by('-data_richiesta', 'id')
        )

        # Raggruppa per passaggio in modo da mostrare una card pulita per ogni passaggio da avvallare
        passi_in_attesa_map = {}
        for avv in tutti_avvalli_attesa:
            pid = avv.passo_id
            if pid not in passi_in_attesa_map:
                tutti_del_passo = list(avv.passo.avvalli.select_related('dipendente').all())
                passi_in_attesa_map[pid] = {
                    'passo': avv.passo,
                    'pratica': avv.passo.procedura,
                    'responsabile': avv.passo.procedura.dipendente or avv.richiesto_da,
                    'nota_richiesta': avv.nota_richiesta,
                    'data_richiesta': avv.data_richiesta,
                    'avvalli_tutti': tutti_del_passo,
                    'avvalli_in_attesa': [a for a in tutti_del_passo if a.stato == 'IN_ATTESA'],
                    'is_for_current_operatore': False,
                    'mio_avvallo': None,
                }
            if operatore and avv.dipendente_id == operatore.id:
                passi_in_attesa_map[pid]['is_for_current_operatore'] = True
                passi_in_attesa_map[pid]['mio_avvallo'] = avv

        passi_da_avvallare = list(passi_in_attesa_map.values())

        # 2. Passaggi appena avvallati (tutti OK) per le procedure di cui l'operatore corrente è Responsabile
        passi_avvallati_per_responsabile = []
        mie_procedure_attive = []
        if operatore:
            mie_procedure_attive = list(
                ProceduraAvviata.objects.filter(
                    stato='IN_CORSO',
                    dipendente=operatore,
                )
                .select_related('cliente', 'modello', 'dipendente')
                .prefetch_related('passaggi__avvalli__dipendente')
                .order_by('-id')
            )
            for proc in mie_procedure_attive:
                for p in proc.passaggi.all():
                    avvs = list(p.avvalli.all())
                    if avvs and all(a.stato == 'APPROVATO' for a in avvs) and any(not a.letto_da_responsabile for a in avvs):
                        passi_avvallati_per_responsabile.append({
                            'passo': p,
                            'pratica': proc,
                            'avvalli': avvs,
                            'nomi_approvatori': ", ".join(f"{a.dipendente.nome} {a.dipendente.cognome}" for a in avvs),
                        })

        # 3. Richieste di avvallo ore extra (in attesa + esiti recenti non ancora letti)
        avvalli_ore_extra_attesa = []
        avv_ore_qs = (
            RichiestaAvvalloOreExtra.objects.filter(stato='IN_ATTESA')
            .select_related('dipendente', 'cliente', 'responsabile', 'richiesto_da')
            .order_by('-data_richiesta', '-id')
        )
        for avv in avv_ore_qs:
            is_for_me = bool(operatore and avv.responsabile_id == operatore.id)
            is_my_req = bool(operatore and avv.richiesto_da_id == operatore.id)
            if not operatore or is_for_me or is_my_req:
                avvalli_ore_extra_attesa.append({
                    'obj': avv,
                    'ore_hhmm': format_ore_hhmm(avv.ore_richieste),
                    'is_for_current_operatore': is_for_me,
                })

        avvalli_ore_extra_esiti = []
        if operatore:
            esiti_qs = (
                RichiestaAvvalloOreExtra.objects.filter(
                    richiesto_da=operatore,
                    stato__in=['APPROVATA', 'MODIFICATA_E_APPROVATA', 'RIFIUTATA'],
                    letto_da_richiedente=False,
                )
                .select_related('dipendente', 'cliente', 'responsabile')
                .order_by('-data_risposta', '-id')[:10]
            )
            for es in esiti_qs:
                ore_eff = es.ore_approvate if es.ore_approvate is not None else es.ore_richieste
                avvalli_ore_extra_esiti.append({
                    'obj': es,
                    'ore_richieste_hhmm': format_ore_hhmm(es.ore_richieste),
                    'ore_approvate_hhmm': format_ore_hhmm(ore_eff),
                })

        passi_visibili = [
            item for item in passi_da_avvallare
            if (not operatore or item.get('is_for_current_operatore') or (item.get('responsabile') and item['responsabile'].id == operatore.id))
        ]
        totale_avvisi = (
            len(passi_visibili)
            + len(passi_avvallati_per_responsabile)
            + (len(mie_procedure_attive) if operatore else 0)
            + len(avvalli_ore_extra_attesa)
            + len(avvalli_ore_extra_esiti)
        )
        ha_urgenze_avvallo = bool(passi_visibili or avvalli_ore_extra_attesa)

        return {
            'operatore': operatore,
            'operatori_rapidi': operatori_rapidi,
            'passi_da_avvallare': passi_da_avvallare,
            'passi_avvallati_per_responsabile': passi_avvallati_per_responsabile,
            'mie_procedure_attive': mie_procedure_attive,
            'avvalli_ore_extra_attesa': avvalli_ore_extra_attesa,
            'avvalli_ore_extra_esiti': avvalli_ore_extra_esiti,
            'totale_avvisi_procedure': totale_avvisi,
            'ha_urgenze_avvallo': ha_urgenze_avvallo,
        }
    except Exception:
        return {
            'operatore': None,
            'operatori_rapidi': [],
            'passi_da_avvallare': [],
            'passi_avvallati_per_responsabile': [],
            'mie_procedure_attive': [],
            'avvalli_ore_extra_attesa': [],
            'avvalli_ore_extra_esiti': [],
            'totale_avvisi_procedure': 0,
            'ha_urgenze_avvallo': False,
        }

@register.inclusion_tag('admin/widgets/telegram_feed_widget.html')
def telegram_feed_widget():
    from core.models import TimeTracking, Assenza, Segnalazione
    from core.services import get_richieste_sostituzione_per_assenza

    # Ultime 10 Ore Lavorate inviate dai dipendenti (Telegram / WebApp)
    latest_hours = list(TimeTracking.objects.filter(
        source__in=['TELEGRAM', 'WEBAPP'],
        ore_dichiarate__gt=0,
    ).select_related(
        'dipendente', 'assegnazione__cliente', 'assegnazione__turno__squadra'
    ).order_by('-id')[:10])

    # Ultime 10 Assenze
    latest_absences = list(Assenza.objects.select_related('dipendente').order_by('-id')[:10])
    for item in latest_absences:
        richieste = list(get_richieste_sostituzione_per_assenza(item))
        item.tot_richieste_sost = len(richieste)
        item.coperte_sost = sum(1 for r in richieste if r.stato in ('ACCETTATA', 'COMPLETATA'))
        item.in_attesa_tg_sost = sum(1 for r in richieste if r.stato == 'INVIATA')
        aperta = next((r for r in richieste if r.stato not in ('ACCETTATA', 'COMPLETATA')), richieste[0] if richieste else None)
        item.prima_richiesta_id = aperta.id if aperta else None
        item.sostituto_corrente_nome = f"{aperta.sostituto.cognome} {aperta.sostituto.nome}" if (aperta and aperta.sostituto) else None
        item.is_avvallata = item.stato_approvazione in ('APPROVATA_AMMINISTRAZIONE', 'APPROVATA') or item.is_processed

    # Ultime 10 Segnalazioni
    latest_reports = list(Segnalazione.objects.select_related(
        'dipendente'
    ).order_by('-id')[:10])

    ore_da_validare = sum(1 for h in latest_hours if not h.is_validated)
    assenze_da_gestire = sum(
        1 for a in latest_absences
        if not (a.is_processed and a.tot_richieste_sost > 0 and a.coperte_sost == a.tot_richieste_sost)
    )
    segnalazioni_aperte = sum(1 for r in latest_reports if not r.risolto)
    totale_da_vedere = ore_da_validare + assenze_da_gestire + segnalazioni_aperte

    return {
        'latest_hours': latest_hours,
        'latest_absences': latest_absences,
        'latest_reports': latest_reports,
        'ore_da_validare': ore_da_validare,
        'assenze_da_gestire': assenze_da_gestire,
        'segnalazioni_aperte': segnalazioni_aperte,
        'totale_da_vedere': totale_da_vedere,
    }

@register.inclusion_tag('admin/widgets/expiring_contracts_widget.html')
def expiring_contracts_widget():
    from core.models import ProgrammazioneRicorrente
    today = timezone.now().date()
    threshold = today + timedelta(days=30)
    
    # Programmazioni con data_fine_contratto entro 30 giorni o già scadute (ma non troppo vecchie)
    past_limit = today - timedelta(days=7)  # Mostra scadute fino a 7 giorni fa
    expiring = ProgrammazioneRicorrente.objects.filter(
        data_fine_contratto__isnull=False,
        data_fine_contratto__gte=past_limit,
        data_fine_contratto__lte=threshold
    ).select_related('cliente', 'squadra_abituale').order_by('data_fine_contratto')
    
    contracts = []
    for prog in expiring:
        days_left = (prog.data_fine_contratto - today).days
        contracts.append({
            'prog': prog,
            'cliente': prog.cliente.ragione_sociale,
            'cliente_id': prog.cliente_id,
            'tipo': prog.get_tipo_ripetizione_display(),
            'giorno': 'Ogni giorno' if prog.tipo_ripetizione == 'GIORNALIERO' else (prog.get_giorno_settimana_display() if prog.giorno_settimana is not None else f"Giorno {prog.giorno_mese}"),
            'data_fine': prog.data_fine_contratto,
            'days_left': days_left,
            'is_expired': days_left < 0,
            'is_urgent': 0 <= days_left <= 7,
            'prog_id': prog.pk,
        })
    
    return {
        'contracts': contracts,
        'has_expiring': bool(contracts),
    }


@register.inclusion_tag('admin/widgets/alert_clienti_dati_mancanti_widget.html', takes_context=True)
def alert_clienti_dati_mancanti_widget(context):
    """
    Widget di notifica in evidenza sulla Home del Portale:
    ricorda all'amministrazione e ai responsabili di recuperare i dati mancanti dei clienti
    (P.IVA/CF, indirizzo sede, canone contrattuale) per poter fatturare a fine mese.
    """
    from core.models import Cliente, AssegnazioneTurno, ProgrammazioneRicorrente, RichiestaStraordinaria
    import datetime, re

    today = timezone.now().date()
    inizio_mese = datetime.date(today.year, today.month, 1)

    try:
        con_turni = set(AssegnazioneTurno.objects.filter(turno__data__gte=inizio_mese).values_list('cliente_id', flat=True))
        con_prog = set(ProgrammazioneRicorrente.objects.values_list('cliente_id', flat=True))
        con_straord = set(RichiestaStraordinaria.objects.filter(data_inizio__gte=inizio_mese).values_list('cliente_id', flat=True))
        operativi_ids = con_turni | con_prog | con_straord

        critici = []
        altri_senza_canone = []

        for c in Cliente.objects.all().order_by('ragione_sociale'):
            note_lower = (c.note_mansioni or '').lower()
            is_tg = 'telegram' in note_lower
            is_operativo = c.id in operativi_ids

            has_piva_cf = bool((c.partita_iva and c.partita_iva.strip()) or (c.codice_fiscale and c.codice_fiscale.strip()))
            has_indirizzo = bool(c.indirizzo_sede and len(c.indirizzo_sede.strip()) >= 3)
            has_canone = bool((c.importo_mensile_contratto and c.importo_mensile_contratto > 0) or (c.ore_mensili_contratto and c.ore_mensili_contratto > 0))

            mancanti = []
            if not has_piva_cf:
                mancanti.append("Partita IVA / Codice Fiscale")
            if not has_indirizzo:
                mancanti.append("Indirizzo sede legale")
            if not has_canone:
                mancanti.append("Canone mensile o Ore contratto")

            if not mancanti:
                continue

            resp_tg = None
            if is_tg:
                m_resp = re.search(r'registrato via bot telegram da (.*?)(?:$|\.|\n)', c.note_mansioni or '', re.IGNORECASE)
                if m_resp:
                    resp_tg = m_resp.group(1).strip()

            if is_tg:
                critici.append({
                    'cliente': c,
                    'mancanti': mancanti,
                    'is_telegram': True,
                    'is_operativo': is_operativo,
                    'responsabile_registrazione': resp_tg,
                    'priorita': 1,
                    'motivo': "Registrato da Telegram (da completare)",
                })
            elif is_operativo and (not has_piva_cf or not has_indirizzo):
                critici.append({
                    'cliente': c,
                    'mancanti': mancanti,
                    'is_telegram': False,
                    'is_operativo': True,
                    'responsabile_registrazione': None,
                    'priorita': 2,
                    'motivo': "Cliente Operativo con dati fiscali mancanti",
                })
            elif is_operativo and not has_canone:
                altri_senza_canone.append({
                    'cliente': c,
                    'mancanti': mancanti,
                    'is_telegram': False,
                    'is_operativo': True,
                })

        critici.sort(key=lambda x: (x['priorita'], x['cliente'].ragione_sociale.lower()))
        return {
            'clienti_critici': critici,
            'totale_critici': len(critici),
            'altri_senza_canone': altri_senza_canone,
            'totale_altri_senza_canone': len(altri_senza_canone),
        }
    except Exception:
        return {
            'clienti_critici': [],
            'totale_critici': 0,
            'altri_senza_canone': [],
            'totale_altri_senza_canone': 0,
        }
