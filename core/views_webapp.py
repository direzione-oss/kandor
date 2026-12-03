import json
from datetime import datetime, date, time, timedelta
from decimal import Decimal
from urllib.parse import quote_plus

from django.http import JsonResponse, HttpResponse, HttpResponseRedirect
from django.shortcuts import render, get_object_or_404
from django.utils import timezone
from django.db.models import Q
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.decorators.csrf import csrf_exempt

from .models import (
    Dipendente,
    Cliente,
    Squadra,
    Turno,
    AssegnazioneTurno,
    TimeTracking,
    ProximityLog,
    Assenza,
    Segnalazione,
    MessaggioChat,
    RichiestaSostituzione,
    ResponsabileArea,
    CorsoDipendente,
    ensure_corsi_per_dipendente,
    CedolinoDipendente,
    ProdottoMagazzino,
    ConsegnaRichiestaMateriale,
    DotazionePersonaleDipendente,
    IspezioneQualitaCantiere,
    ensure_default_prodotti_magazzino,
)


SESSION_KEY_DIP_ID = 'dipendente_app_id'
PRIVACY_POLICY_VERSION = '1.0'


def _has_accepted_privacy(dip):
    if not dip:
        return False
    return bool(dip.privacy_accettata and dip.privacy_versione == PRIVACY_POLICY_VERSION)


def _get_client_ip(request):
    x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
    if x_forwarded_for:
        return x_forwarded_for.split(',')[0].strip()
    return (request.META.get('REMOTE_ADDR') or '').strip() or None


def _get_photo_url(dip):
    if not dip:
        return None
    if dip.foto and hasattr(dip.foto, 'url'):
        try:
            if dip.foto.url:
                return dip.foto.url
        except Exception:
            pass
    if dip.foto_url:
        return dip.foto_url
    if dip.foto_profilo_url:
        return dip.foto_profilo_url
    return None


def _get_logged_dipendente(request):
    # 1. Permetti accesso prioritario tramite Magic Link firmato (?token=... o POST token)
    token_q = (request.GET.get('token') or request.POST.get('token') or '').strip()
    if token_q:
        from .security_service import verify_magic_token
        dip_id, cf_token = verify_magic_token(token_q)
        if dip_id and cf_token:
            cand = Dipendente.objects.filter(pk=dip_id, codice_fiscale__iexact=cf_token, stato='ATTIVO').first()
            if cand:
                request.session[SESSION_KEY_DIP_ID] = cand.pk
                request.session['dipendente_webapp_auth'] = True
                request.session.set_expiry(60 * 60 * 24 * 90)
                return cand

    # 2. Permetti accesso diretto tramite link legacy personale (?cf=...&pin=...)
    cf_q = (request.GET.get('cf') or '').strip().upper().replace(' ', '')
    pin_q = (request.GET.get('pin') or '').strip()
    if cf_q and pin_q:
        cand = Dipendente.objects.filter(codice_fiscale__iexact=cf_q, stato='ATTIVO').first()
        if cand and cand.pin_accesso and cand.pin_accesso.strip() == pin_q:
            request.session[SESSION_KEY_DIP_ID] = cand.pk
            request.session['dipendente_webapp_auth'] = True
            request.session.set_expiry(60 * 60 * 24 * 90)
            return cand

    # Permetti allo staff admin di aprire l'anteprima rapida di un dipendente con ?preview_dip_id=XX
    preview_id = request.GET.get('preview_dip_id')
    if preview_id and getattr(request, 'user', None) and request.user.is_authenticated and request.user.is_staff:
        try:
            dip = Dipendente.objects.filter(pk=int(preview_id)).first()
            if dip:
                request.session[SESSION_KEY_DIP_ID] = dip.pk
                request.session.set_expiry(60 * 60 * 24 * 90)
                return dip
        except (ValueError, TypeError):
            pass

    dip_id = request.session.get(SESSION_KEY_DIP_ID)
    if not dip_id:
        return None
    dip = Dipendente.objects.filter(pk=dip_id, stato='ATTIVO').first()
    if not dip:
        request.session.pop(SESSION_KEY_DIP_ID, None)
        return None
    return dip


def _calcola_ore_previste(assign):
    if assign.ore_previste_contratto and assign.ore_previste_contratto > 0:
        return round(float(assign.ore_previste_contratto), 1)
    if assign.orario_inizio_previsto and assign.orario_fine_previsto:
        dt_start = datetime.combine(date.today(), assign.orario_inizio_previsto)
        dt_end = datetime.combine(date.today(), assign.orario_fine_previsto)
        if dt_end < dt_start:
            dt_end += timedelta(days=1)
        diff = (dt_end - dt_start).total_seconds() / 3600.0
        if diff > 0:
            return round(diff, 1)
    return 4.0


_SENTINEL = object()


def _serialize_assign_for_dipendente(assign, dipendente, sost_assign_ids=None, tt=_SENTINEL):
    sost_assign_ids = sost_assign_ids or set()
    if tt is _SENTINEL:
        tt = TimeTracking.objects.filter(dipendente=dipendente, assegnazione=assign).first()
    squadra = assign.turno.squadra if assign.turno else None
    # Usa il set già pre-caricato da prefetch_related('dipendenti_esclusi') senza generare query SQL extra
    esclusi_ids = {d.pk for d in assign.dipendenti_esclusi.all()}

    compagni = []
    if squadra and assign.id not in sost_assign_ids:
        # Filtra in memoria i componenti già pre-caricati da prefetch_related('turno__squadra__componenti')
        membri = [c for c in squadra.componenti.all() if c.stato == 'ATTIVO']
        if squadra.caposquadra and squadra.caposquadra.stato == 'ATTIVO' and all(m.pk != squadra.caposquadra_id for m in membri):
            membri.insert(0, squadra.caposquadra)
        for m in membri:
            if m.pk != dipendente.pk:
                compagni.append({
                    'id': m.pk,
                    'nome': f"{m.nome} {m.cognome}",
                    'presente': m.pk not in esclusi_ids,
                })

    indirizzo = assign.cliente.indirizzo_sede if assign.cliente else ''
    maps_url = f"https://www.google.com/maps/search/?api=1&query={quote_plus(indirizzo)}" if indirizzo else ''
    ore_prev = _calcola_ore_previste(assign)
    mansione = assign.mansione_svolta or (assign.cliente.note_mansioni if assign.cliente else '') or ''
    from .utils_ore import format_ore_hhmm, format_ore_estese

    GIORNI_SETT = ['Lunedì', 'Martedì', 'Mercoledì', 'Giovedì', 'Venerdì', 'Sabato', 'Domenica']
    d = assign.turno.data
    giorno_nome = GIORNI_SETT[d.weekday()]

    return {
        'id': assign.id,
        'cliente_id': assign.cliente_id,
        'data_iso': d.strftime('%Y-%m-%d'),
        'data_str': f"{giorno_nome} {d.strftime('%d/%m/%Y')}",
        'data_breve': f"{GIORNI_SETT[d.weekday()][:3]} {d.strftime('%d/%m')}",
        'cliente_nome': assign.cliente.ragione_sociale if assign.cliente else 'Cliente',
        'cliente_indirizzo': indirizzo,
        'maps_url': maps_url,
        'orario_inizio': assign.orario_inizio_previsto.strftime('%H:%M') if assign.orario_inizio_previsto else '',
        'orario_fine': assign.orario_fine_previsto.strftime('%H:%M') if assign.orario_fine_previsto else '',
        'ore_previste': ore_prev,
        'mansione': mansione,
        'squadra_nome': squadra.nome if squadra else '',
        'mezzo_nome': str(assign.turno.mezzo) if (assign.turno and assign.turno.mezzo) else '',
        'is_sostituzione': assign.id in sost_assign_ids,
        'is_compilato': bool(tt and tt.ore_dichiarate is not None),
        'ore_dichiarate': float(tt.ore_dichiarate) if (tt and tt.ore_dichiarate is not None) else None,
        'ore_dichiarate_hhmm': format_ore_hhmm(tt.ore_dichiarate, include_zero=False) if (tt and tt.ore_dichiarate is not None) else '',
        'ore_dichiarate_fmt': format_ore_estese(tt.ore_dichiarate) if (tt and tt.ore_dichiarate is not None) else '',
        'ore_dichiarate_str': format_ore_hhmm(tt.ore_dichiarate, include_zero=False) if (tt and tt.ore_dichiarate is not None) else format_ore_hhmm(ore_prev),
        'ore_previste_hhmm': format_ore_hhmm(ore_prev),
        'ore_previste_str': format_ore_hhmm(ore_prev),
        'note_dichiarate': (tt.note or '') if tt else '',
        'has_check_in': bool(tt and tt.check_in),
        'has_check_out': bool(tt and tt.check_out),
        'check_in_str': timezone.localtime(tt.check_in).strftime('%H:%M') if (tt and tt.check_in) else '',
        'check_out_str': timezone.localtime(tt.check_out).strftime('%H:%M') if (tt and tt.check_out) else '',
        'compagni': compagni,
        'compagni_json': json.dumps(compagni),
    }


def _get_assegnazioni_dipendente(dipendente, data_inizio, data_fine=None):
    if data_fine is None:
        data_fine = data_inizio

    sost_assign_ids = set(
        RichiestaSostituzione.objects.filter(
            sostituto=dipendente,
            stato__in=['ACCETTATA', 'COMPLETATA'],
            assegnazione_originale__turno__data__gte=data_inizio,
            assegnazione_originale__turno__data__lte=data_fine,
        ).values_list('assegnazione_originale_id', flat=True)
    )

    assign_list = list(
        AssegnazioneTurno.objects.filter(
            turno__data__gte=data_inizio,
            turno__data__lte=data_fine,
        )
        .filter(
            Q(turno__squadra__componenti=dipendente)
            | Q(turno__squadra__caposquadra=dipendente)
            | Q(id__in=sost_assign_ids)
            | Q(timetracks__dipendente=dipendente)
        )
        .select_related('cliente', 'turno', 'turno__squadra', 'turno__squadra__caposquadra', 'turno__mezzo')
        .prefetch_related('dipendenti_esclusi', 'turno__squadra__componenti')
        .distinct()
        .order_by('turno__data', 'orario_inizio_previsto')
    )

    if not assign_list:
        return []

    # Pre-carica tutti i TimeTracking del dipendente per i turni trovati in 1 sola query (zero N+1)
    assign_ids = [a.id for a in assign_list]
    tt_map = {
        t.assegnazione_id: t
        for t in TimeTracking.objects.filter(dipendente=dipendente, assegnazione_id__in=assign_ids)
    }

    result = []
    for a in assign_list:
        tt_obj = tt_map.get(a.id)
        # Se è stato escluso dal turno (e non ha compilato ore né è sostituto), non mostrarlo
        esclusi_pks = {d.pk for d in a.dipendenti_esclusi.all()}
        if dipendente.pk in esclusi_pks and a.id not in sost_assign_ids:
            if tt_obj is None:
                continue
        result.append(
            _serialize_assign_for_dipendente(
                a,
                dipendente,
                sost_assign_ids=sost_assign_ids,
                tt=tt_obj,
            )
        )
    return result


@xframe_options_exempt
def dipendente_app_login_view(request):
    dip = _get_logged_dipendente(request)
    if dip:
        return HttpResponseRedirect('/app/')

    error = None
    cf_val = (request.GET.get('cf') or '').strip().upper().replace(' ', '')
    pin_get = (request.GET.get('pin') or '').strip()
    if cf_val and pin_get:
        error = "Il link di accesso automatico non è aggiornato (PIN modificato o profilo non attivo). Inserisci il tuo PIN aggiornato."

    if request.method == 'POST':
        cf_val = (request.POST.get('codice_fiscale') or '').strip().upper().replace(' ', '')
        pin_val = (request.POST.get('pin_accesso') or '').strip()
        client_ip = _get_client_ip(request)

        from .security_service import check_login_rate_limit, record_login_failure, reset_login_attempts

        if not cf_val or not pin_val:
            error = "Inserisci sia il Codice Fiscale sia il PIN di 4 cifre."
        else:
            is_allowed, attempts_left, retry_after = check_login_rate_limit(cf_val, ip=client_ip, max_attempts=5, window_seconds=900)
            if not is_allowed:
                error = f"⛔ Troppi tentativi falliti. Per sicurezza l'accesso è temporaneamente bloccato per {int(retry_after // 60) or 15} minuti. Riprova più tardi."
            else:
                cand = Dipendente.objects.filter(codice_fiscale__iexact=cf_val).first()
                if not cand:
                    record_login_failure(cf_val, ip=client_ip)
                    error = "Codice Fiscale non trovato in archivio. Verifica di averlo scritto correttamente."
                elif cand.stato != 'ATTIVO':
                    error = "Questo profilo dipendente risulta non attivo. Contatta l'Amministrazione."
                else:
                    # Assicura che abbia un PIN
                    if not cand.pin_accesso:
                        cand.save()
                    if cand.pin_accesso.strip() != pin_val:
                        cur_fails = record_login_failure(cf_val, ip=client_ip)
                        rimasti = max(0, 5 - cur_fails)
                        if rimasti > 0:
                            error = f"PIN di accesso non corretto. Tentativi rimasti: {rimasti}."
                        else:
                            error = "⛔ Troppi tentativi falliti. L'accesso è ora bloccato per 15 minuti."
                    else:
                        reset_login_attempts(cf_val, ip=client_ip)
                        request.session[SESSION_KEY_DIP_ID] = cand.pk
                        request.session['dipendente_webapp_auth'] = True
                        # Sessione persistente per 90 giorni sul cellulare
                        request.session.set_expiry(60 * 60 * 24 * 90)
                        return HttpResponseRedirect('/app/')

    return render(request, 'core/dipendente_login.html', {
        'error': error,
        'cf_val': cf_val,
    })


@xframe_options_exempt
def dipendente_app_logout_view(request):
    request.session.pop(SESSION_KEY_DIP_ID, None)
    return HttpResponseRedirect('/app/login/')


@xframe_options_exempt
def dipendente_app_view(request):
    dip = _get_logged_dipendente(request)
    if not dip:
        return HttpResponseRedirect('/app/login/')

    # Verifica accettazione una tantum dell'Informativa Privacy iniziale
    if not _has_accepted_privacy(dip):
        privacy_error = None
        if request.method == 'POST' and request.POST.get('action') == 'accetta_privacy':
            if request.POST.get('accetto_privacy') == 'on':
                dip.privacy_accettata = True
                dip.privacy_accettata_il = timezone.now()
                dip.privacy_versione = PRIVACY_POLICY_VERSION
                dip.privacy_ip = _get_client_ip(request)
                dip.save(update_fields=[
                    'privacy_accettata',
                    'privacy_accettata_il',
                    'privacy_versione',
                    'privacy_ip',
                ])
                redirect_url = '/app/'
                qr_cid = request.GET.get('qr_cliente_id')
                if qr_cid and str(qr_cid).isdigit():
                    redirect_url = f'/app/?qr_cliente_id={qr_cid}'
                return HttpResponseRedirect(redirect_url)
            privacy_error = "Per accedere all'App devi spuntare la casella di presa visione e accettazione."

        response = render(request, 'core/dipendente_privacy.html', {
            'dipendente': dip,
            'privacy_versione': PRIVACY_POLICY_VERSION,
            'error': privacy_error,
        })
        response['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
        response['Pragma'] = 'no-cache'
        return response

    today = timezone.now().date()
    active_tab = request.GET.get('tab', 'home')

    # Data selezionata per il calendario
    cal_date_str = request.GET.get('data', '')
    try:
        cal_date = datetime.strptime(cal_date_str, '%Y-%m-%d').date() if cal_date_str else today
    except ValueError:
        cal_date = today

    # 1 & 2. Carica i turni degli ultimi 31 giorni in un unico batch e ricava anche quelli di oggi
    thirty_one_days_ago = today - timedelta(days=31)
    turni_31gg = _get_assegnazioni_dipendente(dip, thirty_one_days_ago, today)
    today_iso_str = today.strftime('%Y-%m-%d')
    turni_oggi = [t for t in turni_31gg if t['data_iso'] == today_iso_str]
    turni_da_compilare = [t for t in turni_31gg if not t['is_compilato']]
    turni_compilati_31gg = [t for t in reversed(turni_31gg) if t['is_compilato']]

    # 3. Turni del giorno selezionato nel Calendario + striscia 7 giorni
    if thirty_one_days_ago <= cal_date <= today:
        cal_iso_str = cal_date.strftime('%Y-%m-%d')
        turni_calendario = [t for t in turni_31gg if t['data_iso'] == cal_iso_str]
    else:
        turni_calendario = _get_assegnazioni_dipendente(dip, cal_date, cal_date)
    start_strip = cal_date - timedelta(days=2)
    GIORNI_BREVI = ['Lun', 'Mar', 'Mer', 'Gio', 'Ven', 'Sab', 'Dom']
    strip_days = []
    for i in range(7):
        d_item = start_strip + timedelta(days=i)
        strip_days.append({
            'iso': d_item.strftime('%Y-%m-%d'),
            'giorno_breve': GIORNI_BREVI[d_item.weekday()],
            'numero': d_item.strftime('%d'),
            'mese': d_item.strftime('%m'),
            'is_selected': d_item == cal_date,
            'is_today': d_item == today,
        })

    # 4. Richieste di sostituzione in attesa di risposta dal dipendente (Sostituto / Jolly)
    richieste_sost_inviate = list(
        RichiestaSostituzione.objects.filter(
            sostituto=dip,
            stato='INVIATA',
            assegnazione_originale__turno__data__gte=today,
        ).select_related(
            'dipendente_assente',
            'assegnazione_originale__cliente',
            'assegnazione_originale__turno',
        ).order_by('assegnazione_originale__turno__data')
    )

    # Se il dipendente è anche Responsabile d'Area, mostra eventuali richieste APERTE
    ra = ResponsabileArea.objects.filter(dipendente=dip).first()
    richieste_ra_aperte = []
    sostituti_disponibili = []
    if ra:
        richieste_ra_aperte = list(
            RichiestaSostituzione.objects.filter(
                responsabile_area=ra,
                stato='APERTA',
                assegnazione_originale__turno__data__gte=today,
            ).select_related(
                'dipendente_assente',
                'assegnazione_originale__cliente',
                'assegnazione_originale__turno',
            ).order_by('assegnazione_originale__turno__data')
        )
        if richieste_ra_aperte:
            sostituti_disponibili = list(
                Dipendente.objects.filter(stato='ATTIVO', is_sostituto=True).order_by('cognome', 'nome')
            )

    # 5. Assenze recenti del dipendente
    assenze_recenti = list(
        Assenza.objects.filter(dipendente=dip).order_by('-data_inizio', '-id')[:15]
    )

    # 6. Messaggi Chat con l'ufficio
    messaggi_chat = list(
        MessaggioChat.objects.filter(dipendente=dip).order_by('-timestamp')[:60]
    )
    messaggi_chat.reverse()

    # 7. Segnalazioni inviate dal dipendente
    segnalazioni_recenti = list(
        Segnalazione.objects.filter(dipendente=dip).order_by('-data_inserimento')[:15]
    )

    # 8. Corsi di formazione e scadenza visita medica
    try:
        ensure_corsi_per_dipendente(dip)
    except Exception:
        pass
    corsi_dip = list(
        CorsoDipendente.objects.filter(dipendente=dip)
        .exclude(stato='NON_PREVISTO')
        .select_related('corso')
        .order_by('corso__ordine', 'corso__nome')
    )
    scadenza_visita_medica = None
    stato_visita_medica = 'NON_INDICATA'
    if dip.data_ultima_visita_medica:
        try:
            scadenza_visita_medica = dip.data_ultima_visita_medica.replace(year=dip.data_ultima_visita_medica.year + 1)
        except ValueError:
            scadenza_visita_medica = dip.data_ultima_visita_medica + timedelta(days=365)
        if scadenza_visita_medica < today:
            stato_visita_medica = 'SCADUTA'
        elif scadenza_visita_medica <= today + timedelta(days=30):
            stato_visita_medica = 'IN_SCADENZA'
        else:
            stato_visita_medica = 'VALIDA'

    # 9. Buste Paga del dipendente
    buste_paga = list(
        CedolinoDipendente.objects.filter(
            Q(dipendente=dip) | Q(codice_fiscale__iexact=dip.codice_fiscale)
        ).select_related('lotto').order_by('-created_at')[:24]
    )

    # 10. Prodotti Magazzino, Richieste Materiali, QR Code Geofence e Ispezioni Mobile
    try:
        ensure_default_prodotti_magazzino()
    except Exception:
        pass
    prodotti_magazzino = list(ProdottoMagazzino.objects.filter(attivo=True).order_by('categoria', 'nome'))
    tutti_clienti = list(Cliente.objects.all().order_by('ragione_sociale'))
    is_ispettore = bool(ra or dip.squadre_capitanate.exists() or dip.livello_contrattuale in ('CAPOSQUADRA', 'RESPONSABILE'))
    if is_ispettore:
        clienti_dipendente = tutti_clienti
    else:
        c_ids = {t['cliente_id'] for t in turni_31gg if t.get('cliente_id')}
        if c_ids:
            clienti_dipendente = list(Cliente.objects.filter(pk__in=c_ids).order_by('ragione_sociale'))
        else:
            clienti_dipendente = tutti_clienti[:50]

    # Controllo eventuale Check-In aperto oggi (senza Check-Out)
    timbratura_aperta_oggi = (
        TimeTracking.objects.filter(
            dipendente=dip,
            check_in__isnull=False,
            check_out__isnull=True,
            assegnazione__turno__data=today,
        )
        .select_related('assegnazione__cliente')
        .order_by('-check_in')
        .first()
    )
    timbratura_aperta_info = None
    if timbratura_aperta_oggi and timbratura_aperta_oggi.assegnazione and timbratura_aperta_oggi.assegnazione.cliente:
        timbratura_aperta_info = {
            'cliente_id': timbratura_aperta_oggi.assegnazione.cliente.id,
            'cliente_nome': timbratura_aperta_oggi.assegnazione.cliente.ragione_sociale,
            'check_in_ora': timezone.localtime(timbratura_aperta_oggi.check_in).strftime('%H:%M'),
            'assign_id': timbratura_aperta_oggi.assegnazione.id,
        }

    richieste_materiali_recenti = list(
        ConsegnaRichiestaMateriale.objects.filter(richiesto_da=dip)
        .select_related('cliente', 'prodotto')
        .order_by('-data_richiesta', '-id')[:15]
    )
    richieste_dotazioni_personali = list(
        DotazionePersonaleDipendente.objects.filter(dipendente=dip)
        .order_by('-data_richiesta', '-id')[:25]
    )
    ispezioni_recenti = []
    if is_ispettore:
        ispezioni_recenti = list(
            IspezioneQualitaCantiere.objects.filter(ispettore=dip)
            .select_related('cliente')
            .order_by('-data_ispezione', '-id')[:10]
        )

    qr_cliente = None
    qr_cliente_id = request.GET.get('qr_cliente_id')
    if qr_cliente_id and str(qr_cliente_id).isdigit():
        qr_cliente = Cliente.objects.filter(pk=int(qr_cliente_id)).first()

    from .turni_service import get_clienti_turni_flessibili_ids
    flessibili_ids = get_clienti_turni_flessibili_ids(dip)

    GIORNI_SETT_FULL = ['Lunedì', 'Martedì', 'Mercoledì', 'Giovedì', 'Venerdì', 'Sabato', 'Domenica']

    context = {
        'dipendente': dip,
        'foto_url': _get_photo_url(dip),
        'today': today,
        'today_iso': today.strftime('%Y-%m-%d'),
        'today_str': f"{GIORNI_SETT_FULL[today.weekday()]} {today.strftime('%d/%m/%Y')}",
        'active_tab': active_tab,
        'turni_oggi': turni_oggi,
        'turni_da_compilare': turni_da_compilare,
        'turni_compilati_31gg': turni_compilati_31gg,
        'cal_date': cal_date,
        'cal_date_iso': cal_date.strftime('%Y-%m-%d'),
        'cal_date_str': f"{GIORNI_SETT_FULL[cal_date.weekday()]} {cal_date.strftime('%d/%m/%Y')}",
        'prev_date_iso': (cal_date - timedelta(days=1)).strftime('%Y-%m-%d'),
        'next_date_iso': (cal_date + timedelta(days=1)).strftime('%Y-%m-%d'),
        'strip_days': strip_days,
        'turni_calendario': turni_calendario,
        'richieste_sost_inviate': richieste_sost_inviate,
        'richieste_ra_aperte': richieste_ra_aperte,
        'sostituti_disponibili': sostituti_disponibili,
        'assenze_recenti': assenze_recenti,
        'messaggi_chat': messaggi_chat,
        'segnalazioni_recenti': segnalazioni_recenti,
        'corsi_dip': corsi_dip,
        'scadenza_visita_medica': scadenza_visita_medica,
        'stato_visita_medica': stato_visita_medica,
        'buste_paga': buste_paga,
        'prodotti_magazzino': prodotti_magazzino,
        'clienti_dipendente': clienti_dipendente,
        'tutti_clienti': tutti_clienti,
        'timbratura_aperta_info': timbratura_aperta_info,
        'richieste_materiali_recenti': richieste_materiali_recenti,
        'richieste_dotazioni_personali': richieste_dotazioni_personali,
        'is_ispettore': is_ispettore,
        'ispezioni_recenti': ispezioni_recenti,
        'qr_cliente': qr_cliente,
        'has_clienti_flessibili': bool(flessibili_ids),
        'clienti_flessibili_count': len(flessibili_ids),
    }
    response = render(request, 'core/dipendente_app.html', context)
    response['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response['Pragma'] = 'no-cache'
    return response


@xframe_options_exempt
def dipendente_app_action_view(request):
    """Endpoint unificato AJAX/POST per tutte le azioni della Web App Dipendenti."""
    dip = _get_logged_dipendente(request)
    if not dip:
        return JsonResponse({'ok': False, 'error': 'Sessione scaduta. Effettua nuovamente il login.', 'redirect': '/app/login/'}, status=401)

    if not _has_accepted_privacy(dip):
        return JsonResponse({'ok': False, 'error': "Devi prima accettare l'Informativa Privacy iniziale.", 'redirect': '/app/'}, status=403)

    if request.method != 'POST':
        return JsonResponse({'ok': False, 'error': 'Metodo non consentito.'}, status=405)

    action = (request.POST.get('action') or '').strip()

    # 1. SALVA ORE TURNO (+ conferma presenze squadra)
    if action == 'salva_ore':
        assign_id = request.POST.get('assign_id')
        ore_raw = (request.POST.get('ore') or '').strip()
        note = (request.POST.get('note') or '').strip()
        presenti_ids_raw = request.POST.getlist('presenti_ids[]') or request.POST.getlist('presenti_ids')
        gestisci_squadra = request.POST.get('gestisci_squadra') == '1'

        try:
            assign = AssegnazioneTurno.objects.select_related('cliente', 'turno', 'turno__squadra').get(pk=int(assign_id))
        except (ValueError, TypeError, AssegnazioneTurno.DoesNotExist):
            return JsonResponse({'ok': False, 'error': 'Turno non trovato.'})

        from .utils_ore import parse_ore_input
        try:
            ore_dec = parse_ore_input(ore_raw)
            if not ore_dec or ore_dec <= 0 or ore_dec > 24:
                return JsonResponse({'ok': False, 'error': 'Inserisci un valore di ore valido (es. 1:34 o 8:00).'})
            ore_val = float(ore_dec)
        except Exception:
            return JsonResponse({'ok': False, 'error': 'Formato ore non valido. Inserisci le ore come ore:minuti (es. 1:34 o 8:00).'})

        ore_prev = _calcola_ore_previste(assign)
        if abs(ore_val - ore_prev) < 0.01:
            note = ''

        tt, _ = TimeTracking.objects.get_or_create(
            dipendente=dip,
            assegnazione=assign,
            defaults={'source': 'WEBAPP'},
        )
        tt.ore_dichiarate = ore_dec
        tt.note = note
        tt.source = 'WEBAPP'
        tt.save()
        # Assicura che chi compila non sia tra gli esclusi
        assign.dipendenti_esclusi.remove(dip)

        # Gestione squadra (come su Telegram _salva_ore_turno)
        squadra = assign.turno.squadra if assign.turno else None
        sost_assign_ids = set(
            RichiestaSostituzione.objects.filter(
                sostituto=dip,
                stato__in=['ACCETTATA', 'COMPLETATA'],
                assegnazione_originale=assign,
            ).values_list('assegnazione_originale_id', flat=True)
        )

        compagni_aggiornati = 0
        compagni_esclusi = 0
        if squadra and assign.id not in sost_assign_ids:
            presenti_set = {int(x) for x in presenti_ids_raw if str(x).isdigit()}
            membri = list(squadra.componenti.filter(stato='ATTIVO'))
            if squadra.caposquadra and squadra.caposquadra.stato == 'ATTIVO' and squadra.caposquadra not in membri:
                membri.insert(0, squadra.caposquadra)

            from .utils_kandor_chat import send_telegram_message

            for comp in membri:
                if comp.pk == dip.pk:
                    continue
                is_present = (comp.pk in presenti_set) if gestisci_squadra else (comp not in assign.dipendenti_esclusi.all())
                if is_present:
                    assign.dipendenti_esclusi.remove(comp)
                    tt_comp, created_comp = TimeTracking.objects.get_or_create(
                        dipendente=comp,
                        assegnazione=assign,
                        defaults={'source': 'WEBAPP'},
                    )
                    if created_comp or not tt_comp.ore_dichiarate:
                        tt_comp.ore_dichiarate = ore_dec
                        tt_comp.note = f"Inserito da {dip.nome} {dip.cognome}" + (f" - {note}" if note else "")
                        tt_comp.source = 'WEBAPP'
                        tt_comp.save()
                        compagni_aggiornati += 1
                        if comp.telegram_chat_id:
                            data_str = assign.turno.data.strftime('%d/%m/%Y')
                            try:
                                send_telegram_message(
                                    comp.telegram_chat_id,
                                    f"ℹ️ *{dip.nome} {dip.cognome}* ha registrato *{format_ore_estese(ore_dec)}* per la squadra "
                                    f"presso *{assign.cliente.ragione_sociale}* ({data_str}).",
                                )
                            except Exception:
                                pass
                else:
                    assign.dipendenti_esclusi.add(comp)
                    TimeTracking.objects.filter(dipendente=comp, assegnazione=assign).delete()
                    compagni_esclusi += 1

        msg = f"✅ Registrate {ore_val:g}h presso {assign.cliente.ragione_sociale}."
        if compagni_aggiornati:
            msg += f" Ore estese a {compagni_aggiornati} colleghi di squadra."
        if compagni_esclusi:
            msg += f" ({compagni_esclusi} colleghi segnati assenti)."
        return JsonResponse({'ok': True, 'message': msg})

    # 2. INVIA COMUNICAZIONE ASSENZA (Malattia, Ferie, Permesso, Legge 104)
    elif action == 'invia_assenza':
        tipo = (request.POST.get('tipo') or 'PERMESSO').strip().upper()
        modalita = (request.POST.get('modalita') or 'GIORNI').strip().upper()
        data_inizio_str = (request.POST.get('data_inizio') or '').strip()
        data_fine_str = (request.POST.get('data_fine') or '').strip()
        ora_inizio_str = (request.POST.get('ora_inizio') or '').strip()
        ora_fine_str = (request.POST.get('ora_fine') or '').strip()
        note = (request.POST.get('note') or '').strip()

        if tipo not in ('MALATTIA', 'FERIE', 'PERMESSO', '104'):
            return JsonResponse({'ok': False, 'error': 'Tipologia di assenza non valida.'})

        if tipo == '104' and not dip.usufruisce_104:
            return JsonResponse({'ok': False, 'error': 'Non risulti abilitato ai permessi Legge 104. Contatta l\'Amministrazione.'})

        try:
            d_start = datetime.strptime(data_inizio_str, '%Y-%m-%d').date()
        except ValueError:
            return JsonResponse({'ok': False, 'error': 'Inserisci una data di inizio valida.'})

        if modalita == 'ORARIA':
            d_end = d_start
            try:
                t_start = datetime.strptime(ora_inizio_str, '%H:%M').time()
                t_end = datetime.strptime(ora_fine_str, '%H:%M').time()
            except ValueError:
                return JsonResponse({'ok': False, 'error': 'Inserisci sia l\'ora di inizio sia l\'ora di fine (es. 08:00 - 12:00).'})
            if t_end <= t_start:
                return JsonResponse({'ok': False, 'error': 'L\'ora di fine deve essere successiva all\'ora di inizio.'})
        else:
            t_start = None
            t_end = None
            try:
                d_end = datetime.strptime(data_fine_str, '%Y-%m-%d').date() if data_fine_str else d_start
            except ValueError:
                d_end = d_start
            if d_end < d_start:
                return JsonResponse({'ok': False, 'error': 'La data di fine non può essere precedente alla data di inizio.'})

        from .utils_kandor_chat import _gestisci_assenza_con_sostituzione
        _gestisci_assenza_con_sostituzione(
            dip,
            tipo=tipo,
            data_inizio=d_start,
            data_fine=d_end,
            ora_inizio=t_start,
            ora_fine=t_end,
        )
        # Aggiorna source e note sull'ultima assenza creata per il dipendente
        ultima_assenza = Assenza.objects.filter(
            dipendente=dip,
            tipo=tipo,
            data_inizio=d_start,
            data_fine=d_end,
        ).order_by('-id').first()
        if ultima_assenza:
            ultima_assenza.source = 'WEBAPP'
            if note:
                ultima_assenza.note = note
            ultima_assenza.save(update_fields=['source', 'note'])

        return JsonResponse({
            'ok': True,
            'message': '✅ Comunicazione di assenza inviata all\'Amministrazione! Riceverai conferma appena sarà validata.',
        })

    # 3. RISPONDI A RICHIESTA DI SOSTITUZIONE (Sostituto / Jolly)
    elif action == 'rispondi_sostituzione':
        richiesta_id = request.POST.get('richiesta_id')
        decisione = (request.POST.get('decisione') or '').strip().lower()
        try:
            richiesta = RichiestaSostituzione.objects.get(pk=int(richiesta_id), sostituto=dip)
        except (ValueError, TypeError, RichiestaSostituzione.DoesNotExist):
            return JsonResponse({'ok': False, 'error': 'Richiesta di sostituzione non trovata.'})

        from .services import gestisci_risposta_sostituto
        accettato = (decisione == 'accetta')
        gestisci_risposta_sostituto(richiesta.pk, accettato=accettato)
        if accettato:
            return JsonResponse({'ok': True, 'message': '✅ Hai accettato la sostituzione! Il turno è stato aggiunto al tuo calendario.'})
        else:
            return JsonResponse({'ok': True, 'message': '❌ Hai rifiutato la sostituzione. L\'Amministrazione è stata avvisata.'})

    # 4. GESTIONE SOSTITUZIONE DA RESPONSABILE D'AREA
    elif action == 'gestisci_sostituzione_ra':
        richiesta_id = request.POST.get('richiesta_id')
        decisione = (request.POST.get('decisione') or '').strip().lower()
        sostituto_id = request.POST.get('sostituto_id')

        ra = ResponsabileArea.objects.filter(dipendente=dip).first()
        if not ra:
            return JsonResponse({'ok': False, 'error': 'Non autorizzato.'}, status=403)

        try:
            richiesta = RichiestaSostituzione.objects.get(pk=int(richiesta_id), responsabile_area=ra)
        except (ValueError, TypeError, RichiestaSostituzione.DoesNotExist):
            return JsonResponse({'ok': False, 'error': 'Richiesta non trovata.'})

        if decisione == 'rifiuta':
            richiesta.stato = 'RIFIUTATA_RA'
            richiesta.save(update_fields=['stato'])
            return JsonResponse({'ok': True, 'message': 'Richiesta di sostituzione rifiutata.'})
        else:
            from .services import approva_e_invia_sostituto
            sost_pk = int(sostituto_id) if (sostituto_id and str(sostituto_id).isdigit()) else None
            ok = approva_e_invia_sostituto(richiesta.pk, sostituto_id=sost_pk)
            if ok:
                return JsonResponse({'ok': True, 'message': '✅ Richiesta approvata e inviata al sostituto!'})
            return JsonResponse({'ok': False, 'error': 'Seleziona un sostituto disponibile.'})

    # 5. INVIA SEGNALAZIONE (Guasti, Materiali, Problemi Cantiere) + TRIAGE IA
    elif action == 'invia_segnalazione':
        testo = (request.POST.get('messaggio') or '').strip()
        if not testo:
            return JsonResponse({'ok': False, 'error': 'Scrivi il testo della segnalazione prima di inviare.'})

        from .utils_kandor_chat import _crea_segnalazione_con_triage_ia
        seg, triage = _crea_segnalazione_con_triage_ia(dip, testo)
        try:
            from .services import notifica_nuovo_messaggio
            notifica_nuovo_messaggio(dip, f"🚨 SEGNALAZIONE APP [{triage['urgenza']} - {triage['categoria']}]: {testo}")
        except Exception:
            pass
        return JsonResponse({
            'ok': True,
            'message': f"🚨 Segnalazione registrata! Triage IA: [{triage['urgenza']}] {triage['categoria']} — {triage['azione_consigliata']}",
            'triage': triage,
        })

    # 6. INVIA MESSAGGIO CHAT ALL'UFFICIO (testo + foto/allegato)
    elif action == 'invia_messaggio_chat':
        testo = (request.POST.get('testo') or '').strip()
        uploaded_files = request.FILES.getlist('allegato')

        if not testo and not uploaded_files:
            return JsonResponse({'ok': False, 'error': 'Scrivi un messaggio o allega un file/foto.'})

        from .utils_kandor_chat import prepare_uploaded_attachments
        from .services import notifica_nuovo_messaggio

        created_msgs = []
        if uploaded_files:
            attachments = prepare_uploaded_attachments(uploaded_files)
            for idx, att in enumerate(attachments):
                cap = testo if idx == 0 else ''
                label_testo = cap if cap else f"📎 Allegato: {att['name']}"
                msg_obj = MessaggioChat.objects.create(
                    dipendente=dip,
                    testo=label_testo,
                    foto_url=att['url'] if att.get('is_image') else '',
                    allegato_url=att['url'] if not att.get('is_image') else '',
                    allegato_nome=att['name'],
                    direzione='IN',
                )
                created_msgs.append(msg_obj)
            try:
                notifica_nuovo_messaggio(dip, testo or f"[Allegato: {attachments[0]['name']}]")
            except Exception:
                pass
        else:
            msg_obj = MessaggioChat.objects.create(
                dipendente=dip,
                testo=testo,
                direzione='IN',
            )
            created_msgs.append(msg_obj)
            try:
                notifica_nuovo_messaggio(dip, testo)
            except Exception:
                pass

        return JsonResponse({
            'ok': True,
            'messages': [
                {
                    'id': m.id,
                    'testo': m.testo,
                    'direzione': m.direzione,
                    'foto_url': m.foto_url or '',
                    'allegato_url': m.allegato_url or '',
                    'allegato_nome': m.allegato_nome or '',
                    'ora': timezone.localtime(m.timestamp).strftime('%d/%m %H:%M'),
                }
                for m in created_msgs
            ],
        })

    # 7. POLLING MESSAGGI CHAT
    elif action == 'poll_chat':
        msgs = list(MessaggioChat.objects.filter(dipendente=dip).order_by('-timestamp')[:60])
        msgs.reverse()
        return JsonResponse({
            'ok': True,
            'messages': [
                {
                    'id': m.id,
                    'testo': m.testo,
                    'direzione': m.direzione,
                    'foto_url': m.foto_url or '',
                    'allegato_url': m.allegato_url or '',
                    'allegato_nome': m.allegato_nome or '',
                    'ora': timezone.localtime(m.timestamp).strftime('%d/%m %H:%M'),
                }
                for m in msgs
            ],
        })

    # 8. AGGIORNA FOTO PROFILO
    elif action == 'aggiorna_foto':
        foto_file = request.FILES.get('foto')
        if not foto_file:
            return JsonResponse({'ok': False, 'error': 'Seleziona o scatta una foto.'})

        dip.foto = foto_file
        dip.save()
        new_url = _get_photo_url(dip)
        if new_url:
            dip.foto_profilo_url = new_url
            dip.save(update_fields=['foto_profilo_url'])
        return JsonResponse({
            'ok': True,
            'message': '📸 Foto profilo aggiornata con successo!',
            'foto_url': new_url or '',
        })

    # 9. ASSISTENTE IA IN LINGUAGGIO NATURALE / VOCALE (registra ore, assenze, segnalazioni)
    elif action == 'assistente_ia':
        testo = (request.POST.get('testo') or '').strip()
        if not testo:
            return JsonResponse({'ok': False, 'error': 'Scrivi o detta una richiesta (es. "Oggi 4 ore" o "Domani malattia").'})

        from .ai_engine import interpreta_messaggio_libero
        from .utils_kandor_chat import _salva_ore_turno, _gestisci_assenza_con_sostituzione, _crea_segnalazione_con_triage_ia

        parsed = interpreta_messaggio_libero(dip, testo)
        intent = parsed.get('intent')

        if intent == 'REGISTRA_ORE' and parsed.get('ore') and parsed.get('assegnazione_id'):
            ass = AssegnazioneTurno.objects.select_related('cliente', 'turno').filter(pk=parsed['assegnazione_id']).first()
            if ass:
                _salva_ore_turno(dip, ass, parsed['ore'], testo)
                return JsonResponse({
                    'ok': True,
                    'intent': 'REGISTRA_ORE',
                    'message': f"🤖 Assistente IA: Registrate {parsed['ore']:g}h per {ass.cliente.ragione_sociale} ({ass.turno.data.strftime('%d/%m/%Y')})!",
                })

        if intent == 'ASSENZA' and parsed.get('tipo_assenza'):
            tipo = parsed['tipo_assenza']
            d_ini = parsed.get('data_inizio') or timezone.now().date()
            d_fin = parsed.get('data_fine') or d_ini
            _gestisci_assenza_con_sostituzione(dip, tipo, f"Richiesta {tipo} via Assistente IA WebApp", "", data_inizio=d_ini, data_fine=d_fin)
            return JsonResponse({
                'ok': True,
                'intent': 'ASSENZA',
                'message': f"🤖 Assistente IA: Inviata richiesta di {tipo} ({d_ini.strftime('%d/%m/%Y')} - {d_fin.strftime('%d/%m/%Y')}) in attesa di avvallo!",
            })

        if intent == 'SEGNALAZIONE':
            seg, triage = _crea_segnalazione_con_triage_ia(dip, testo)
            return JsonResponse({
                'ok': True,
                'intent': 'SEGNALAZIONE',
                'message': f"🤖 Assistente IA: Segnalazione registrata [{triage['urgenza']} - {triage['categoria']}]. {triage['azione_consigliata']}",
            })

        return JsonResponse({
            'ok': False,
            'error': '🤖 Non sono riuscito ad associare automaticamente un turno o un\'assenza. Prova a specificare le ore e il cantiere (es. "Oggi 4 ore da Rossi") oppure "Domani malattia".',
        })

    # 10. RICHIESTA MATERIALI DI CONSUMO DAL CANTIERE (vers. Magazzino & Dotazioni)
    elif action == 'richiedi_materiale':
        cliente_id = request.POST.get('cliente_id')
        prodotto_id = request.POST.get('prodotto_id')
        prodotto_libero = (request.POST.get('prodotto_libero') or '').strip()
        quantita_raw = (request.POST.get('quantita') or '1').strip().replace(',', '.')
        note = (request.POST.get('note') or '').strip()

        if not cliente_id or not str(cliente_id).isdigit():
            return JsonResponse({'ok': False, 'error': 'Seleziona il cantiere / cliente per cui servono i materiali.'})
        cliente = Cliente.objects.filter(pk=int(cliente_id)).first()
        if not cliente:
            return JsonResponse({'ok': False, 'error': 'Cantiere non trovato.'})

        prod = None
        if prodotto_id and str(prodotto_id).isdigit():
            prod = ProdottoMagazzino.objects.filter(pk=int(prodotto_id)).first()
        if not prod and not prodotto_libero:
            return JsonResponse({'ok': False, 'error': 'Seleziona un prodotto dal catalogo o scrivi cosa sta finendo.'})

        try:
            q_dec = Decimal(str(max(0.5, float(quantita_raw))))
        except Exception:
            q_dec = Decimal('1.0')

        costo_u = prod.costo_unitario if prod else Decimal('0.00')
        req_mat = ConsegnaRichiestaMateriale.objects.create(
            cliente=cliente,
            prodotto=prod,
            descrizione_libera=prodotto_libero or (prod.nome if prod else ''),
            quantita=q_dec,
            costo_unitario_applicato=costo_u,
            stato='RICHIESTA',
            richiesto_da=dip,
            urgenza=(request.POST.get('urgenza') or 'NORMALE').strip(),
            data_richiesta=timezone.localdate(),
            note=note,
        )
        nome_mat = prod.nome if prod else prodotto_libero
        try:
            from .services import notifica_nuovo_messaggio
            notifica_nuovo_messaggio(
                dip,
                f"🧴 RICHIESTA MATERIALE CANTIERE [{cliente.ragione_sociale}]: {q_dec:g}x {nome_mat}" + (f" ({note})" if note else ""),
            )
        except Exception:
            pass
        return JsonResponse({
            'ok': True,
            'message': f"🧴 Richiesta inviata al Magazzino: {q_dec:g}x {nome_mat} per {cliente.ragione_sociale}!",
            'id': req_mat.id,
        })

    # 10b. RICHIESTA MATERIALE PERSONALE / VESTIARIO & DPI (Felpa, Maglietta, Scarpe, Giubbino, Scaldacollo, Cerata, Gilet)
    elif action == 'richiedi_materiale_personale':
        oggetto = (request.POST.get('oggetto') or '').strip().upper()
        taglia = (request.POST.get('taglia') or '').strip().upper()
        quantita_raw = request.POST.get('quantita') or '1'
        urgenza = (request.POST.get('urgenza') or 'NORMALE').strip().upper()
        note = (request.POST.get('note') or '').strip()

        OGGETTI_MAP = {
            'FELPA': 'Felpa',
            'MAGLIETTA': 'Maglietta',
            'SCARPE': 'Scarpe Antinfortunistiche',
            'GIUBBINO': 'Giubbino',
            'SCALDACOLLO': 'Scaldacollo',
            'CERATA': 'Cerata',
            'GILET': 'Gilet',
            'ALTRO': 'Altro Materiale Personale',
        }

        if oggetto not in OGGETTI_MAP:
            return JsonResponse({'ok': False, 'error': 'Seleziona un capo o DPI valido (es. Felpa, Maglietta, Scarpe, Giubbino, Scaldacollo, Cerata, Gilet).'})
        if not taglia:
            return JsonResponse({'ok': False, 'error': 'Indica la taglia o il numero per il materiale personale richiesto.'})

        try:
            q_int = max(1, int(quantita_raw))
        except Exception:
            q_int = 1

        req_dot = DotazionePersonaleDipendente.objects.create(
            dipendente=dip,
            oggetto=oggetto,
            taglia=taglia,
            quantita=q_int,
            stato='RICHIESTA',
            urgenza=urgenza if urgenza in ['NORMALE', 'URGENTE'] else 'NORMALE',
            data_richiesta=timezone.localdate(),
            note=note,
        )

        nome_capo = OGGETTI_MAP.get(oggetto, oggetto)
        try:
            from .services import notifica_nuovo_messaggio
            notifica_nuovo_messaggio(
                dip,
                f"🦺 RICHIESTA MATERIALE PERSONALE [{dip.nome} {dip.cognome}]: {q_int}x {nome_capo} (Taglia {taglia})" + (f" ({note})" if note else ""),
            )
        except Exception:
            pass

        return JsonResponse({
            'ok': True,
            'message': f"🦺 Richiesta registrata con successo: {q_int}x {nome_capo} (Taglia {taglia})! Verrà preparata dal magazzino.",
            'id': req_dot.id,
        })

    # 11. TIMBRATURA GEOFENCE GPS / QR CODE IN CANTIERE (Check-In / Check-Out reale + ProximityLog)
    elif action == 'timbra_geofence_gps':
        from .turni_service import registra_timbratura_gps
        assign_id = request.POST.get('assign_id')
        cliente_id = request.POST.get('cliente_id')
        tipo_timbratura = (request.POST.get('tipo_timbratura') or 'CHECK_IN').strip().upper()
        lat_raw = request.POST.get('latitudine') or request.POST.get('lat')
        lon_raw = request.POST.get('longitudine') or request.POST.get('lon')

        # Supporto timestamp retrodatato nativo per sincronizzazione offline
        ts_raw = request.POST.get('timestamp_locale') or request.POST.get('client_timestamp')
        ts_dt = None
        if ts_raw:
            try:
                from dateutil.parser import parse as parse_date
                ts_dt = parse_date(ts_raw)
                if timezone.is_naive(ts_dt):
                    ts_dt = timezone.make_aware(ts_dt, timezone.get_current_timezone())
            except Exception:
                ts_dt = None

        res = registra_timbratura_gps(
            dipendente=dip,
            cliente_id=cliente_id,
            assign_id=assign_id,
            tipo_timbratura=tipo_timbratura,
            lat=lat_raw,
            lon=lon_raw,
            timestamp_rilevato=ts_dt,
            source='WEBAPP',
        )
        return JsonResponse(res, status=200 if res.get('ok') else 400)

    # 12. SALVA SCHEDA ISPEZIONE QUALITÀ CANTIERE DA MOBILE (Responsabili Area / Capisquadra)
    elif action == 'salva_ispezione_mobile':
        ra = ResponsabileArea.objects.filter(dipendente=dip).first()
        if not (ra or dip.is_caposquadra):
            return JsonResponse({'ok': False, 'error': 'Funzione riservata ai Responsabili d\'Area e Capisquadra.'}, status=403)

        cliente_id = request.POST.get('cliente_id')
        if not cliente_id or not str(cliente_id).isdigit():
            return JsonResponse({'ok': False, 'error': 'Seleziona il cantiere ispezionato.'})
        cliente = Cliente.objects.filter(pk=int(cliente_id)).first()
        if not cliente:
            return JsonResponse({'ok': False, 'error': 'Cantiere non trovato.'})

        def _v(key):
            try:
                return max(1, min(5, int(request.POST.get(key) or 5)))
            except Exception:
                return 5

        isp = IspezioneQualitaCantiere(
            cliente=cliente,
            ispettore=dip,
            data_ispezione=timezone.now(),
            voto_ingressi_scale=_v('voto_ingressi_scale'),
            voto_uffici_postazioni=_v('voto_uffici_postazioni'),
            voto_bagni_sanitari=_v('voto_bagni_sanitari'),
            voto_vetrate_infissi=_v('voto_vetrate_infissi'),
            voto_riordino_dotazioni=_v('voto_riordino_dotazioni'),
            note_interne_squadra=(request.POST.get('note_interne_squadra') or '').strip(),
            messaggio_cortesia_cliente=(request.POST.get('messaggio_cortesia_cliente') or '').strip(),
            firma_referente_cliente=(request.POST.get('firma_referente_cliente') or '').strip(),
        )
        if request.FILES.get('foto_1'):
            isp.foto_1 = request.FILES['foto_1']
        if request.FILES.get('foto_2'):
            isp.foto_2 = request.FILES['foto_2']
        isp.save()
        return JsonResponse({
            'ok': True,
            'message': f"⭐ Verbale Ispezione registrato per {cliente.ragione_sociale} (Media {isp.media_voto}/5 - {isp.get_esito_display()})!",
            'pdf_url': f"/qualita-ispezioni/pdf/{isp.id}/",
        })

    return JsonResponse({'ok': False, 'error': f'Azione non riconosciuta: {action}'}, status=400)


def dipendente_app_manifest_view(request):
    manifest = {
        "name": "Kandor - App Dipendenti",
        "short_name": "Kandor",
        "description": "App Dipendenti Kandor: turni, registrazione ore, calendario, assenze, sostituzioni e chat con l'ufficio.",
        "start_url": "/app/",
        "scope": "/app/",
        "display": "standalone",
        "orientation": "portrait",
        "background_color": "#0F172A",
        "theme_color": "#FF6F00",
        "icons": [
            {
                "src": "/app/icon.svg",
                "sizes": "192x192 512x512",
                "type": "image/svg+xml",
                "purpose": "any maskable"
            }
        ]
    }
    return JsonResponse(manifest)


def dipendente_app_icon_view(request):
    svg = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">
  <defs>
    <linearGradient id="bg" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#0F172A"/>
      <stop offset="100%" stop-color="#1E293B"/>
    </linearGradient>
    <linearGradient id="accent" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#FF8F00"/>
      <stop offset="100%" stop-color="#FF6F00"/>
    </linearGradient>
  </defs>
  <rect width="512" height="512" rx="112" fill="url(#bg)"/>
  <circle cx="256" cy="256" r="196" fill="none" stroke="url(#accent)" stroke-width="16" opacity="0.9"/>
  <path d="M168 140 h48 v102 l92 -102 h58 l-98 106 l104 126 h-60 l-78 -96 l-18 20 v76 h-48 z" fill="url(#accent)"/>
</svg>"""
    return HttpResponse(svg, content_type="image/svg+xml")


def dipendente_app_sw_view(request):
    js = """const CACHE_NAME = 'kandor-pwa-v2';
const STATIC_ASSETS = [
  '/app/',
  '/app/manifest.json',
  '/app/icon.svg'
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(STATIC_ASSETS))
  );
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) => Promise.all(
      keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k))
    )).then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  if (event.request.method !== 'GET') return;
  const url = new URL(event.request.url);

  // Network-first con fallback su cache per le pagine dell'app
  if (url.pathname.startsWith('/app/')) {
    event.respondWith(
      fetch(event.request)
        .then((resp) => {
          if (resp && resp.status === 200) {
            const clone = resp.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(event.request, clone));
          }
          return resp;
        })
        .catch(() => caches.match(event.request).then((cached) => cached || caches.match('/app/')))
    );
  }
});
"""
    response = HttpResponse(js, content_type="application/javascript")
    response["Service-Worker-Allowed"] = "/app/"
    return response


@xframe_options_exempt
def dipendente_inserimento_diretto_view(request):
    """
    Sezione dedicata all'Inserimento Diretto delle ore per operatori Jolly e Sostituti,
    apribile direttamente dal Bot Telegram (Mini App) o dalla Web App /app/.
    Consente di selezionare il cliente da tendina, il giorno (Oggi o Data) e le ore in formato ore:minuti.
    """
    dip = _get_logged_dipendente(request)
    if not dip:
        return HttpResponseRedirect('/app/login/')

    from .security_service import generate_magic_token
    from .utils_ore import format_ore_hhmm, format_ore_estese

    today = timezone.localdate()
    yesterday = today - timedelta(days=1)
    GIORNI_SETT = ['Lunedì', 'Martedì', 'Mercoledì', 'Giovedì', 'Venerdì', 'Sabato', 'Domenica']
    today_str = f"{GIORNI_SETT[today.weekday()]} {today.strftime('%d/%m/%Y')}"

    from .turni_service import get_clienti_abbinati_ids, get_clienti_turni_flessibili_ids

    is_jolly_sost = bool(getattr(dip, 'is_jolly', False) or getattr(dip, 'is_sostituto', False))
    flessibili_ids = get_clienti_turni_flessibili_ids(dip)
    is_autorizzato = is_jolly_sost or bool(flessibili_ids)
    solo_flessibili = (not is_jolly_sost) and bool(flessibili_ids)
    ruoli_badges = []
    if getattr(dip, 'is_jolly', False):
        ruoli_badges.append('Jolly')
    if getattr(dip, 'is_sostituto', False):
        ruoli_badges.append('Sostituto')
    if flessibili_ids:
        ruoli_badges.append('Turni Flessibili')

    tutti_clienti = list(Cliente.objects.all().order_by('ragione_sociale'))
    if is_jolly_sost:
        abbinati_ids = get_clienti_abbinati_ids(dip)
        clienti_ricorrenti = [c for c in tutti_clienti if c.id in abbinati_ids]
        altri_clienti = [c for c in tutti_clienti if c.id not in abbinati_ids]
    else:
        clienti_ricorrenti = [c for c in tutti_clienti if c.id in flessibili_ids]
        altri_clienti = []

    # Clienti recenti su cui questo operatore ha lavorato negli ultimi 60 giorni
    clienti_recenti_ids = []
    seen_recent = set()
    recent_tts = (
        TimeTracking.objects.filter(
            dipendente=dip,
            assegnazione__turno__data__gte=today - timedelta(days=60),
            assegnazione__cliente__isnull=False,
        )
        .select_related('assegnazione__cliente')
        .order_by('-assegnazione__turno__data', '-id')[:40]
    )
    clienti_recenti = []
    for rtt in recent_tts:
        cli = rtt.assegnazione.cliente
        if cli.id not in seen_recent:
            seen_recent.add(cli.id)
            clienti_recenti.append(cli)
            clienti_recenti_ids.append(cli.id)
            if len(clienti_recenti) >= 8:
                break

    # Ultimi inserimenti registrati dal dipendente (ultimi 15 giorni / max 10 record)
    ultimi_tt = list(
        TimeTracking.objects.filter(dipendente=dip)
        .select_related('assegnazione__cliente', 'assegnazione__turno')
        .order_by('-assegnazione__turno__data', '-id')[:10]
    )
    ultimi_inserimenti = []
    for tt in ultimi_tt:
        if not tt.assegnazione or not tt.assegnazione.turno or not tt.assegnazione.cliente:
            continue
        ultimi_inserimenti.append({
            'id': tt.id,
            'cliente_nome': tt.assegnazione.cliente.ragione_sociale,
            'data_str': tt.assegnazione.turno.data.strftime('%d/%m/%Y'),
            'data_iso': tt.assegnazione.turno.data.isoformat(),
            'ore_hhmm': format_ore_hhmm(tt.ore_dichiarate, include_zero=False) or '0:00',
            'ore_estese': format_ore_estese(tt.ore_dichiarate),
            'is_validated': tt.is_validated,
            'note': tt.note or '',
        })

    magic_token = ''
    if dip.codice_fiscale:
        magic_token = generate_magic_token(dip.pk, dip.codice_fiscale)

    context = {
        'dipendente': dip,
        'is_autorizzato': is_autorizzato,
        'is_jolly_sost': is_jolly_sost,
        'solo_flessibili': solo_flessibili,
        'ruoli_badges': ruoli_badges,
        'today_iso': today.isoformat(),
        'yesterday_iso': yesterday.isoformat(),
        'today_str': today_str,
        'tutti_clienti': tutti_clienti,
        'clienti_ricorrenti': clienti_ricorrenti,
        'altri_clienti': altri_clienti,
        'clienti_recenti': clienti_recenti,
        'ultimi_inserimenti': ultimi_inserimenti,
        'magic_token': magic_token,
        'app_url': f"/app/?token={magic_token}" if magic_token else "/app/",
    }
    response = render(request, 'core/dipendente_inserimento_diretto.html', context)
    response['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response['Pragma'] = 'no-cache'
    return response


@csrf_exempt
@xframe_options_exempt
def dipendente_inserimento_diretto_salva_view(request):
    """Endpoint POST AJAX per salvare un Inserimento Diretto ore (Jolly/Sostituti)."""
    if request.method != 'POST':
        return JsonResponse({'ok': False, 'error': 'Metodo non consentito.'}, status=405)

    dip = _get_logged_dipendente(request)
    if not dip:
        return JsonResponse({
            'ok': False,
            'error': 'Sessione scaduta. Riapri "Inserimento Diretto" dal Bot Telegram.',
        }, status=401)

    is_jolly_sost = bool(getattr(dip, 'is_jolly', False) or getattr(dip, 'is_sostituto', False))

    cliente_id_raw = (request.POST.get('cliente_id') or '').strip()
    modalita_giorno = (request.POST.get('modalita_giorno') or 'oggi').strip().lower()
    data_str = (request.POST.get('data_giorno') or '').strip()
    ore_raw = (request.POST.get('ore_minuti') or '').strip()
    note = (request.POST.get('note') or '').strip()

    if not cliente_id_raw or not cliente_id_raw.isdigit():
        return JsonResponse({'ok': False, 'error': 'Seleziona un cliente dalla tendina.'}, status=400)

    cliente = Cliente.objects.filter(pk=int(cliente_id_raw)).first()
    if not cliente:
        return JsonResponse({'ok': False, 'error': 'Cliente selezionato non trovato.'}, status=404)

    from .turni_service import is_dipendente_abilitato_cliente_flessibile
    if not is_jolly_sost and not is_dipendente_abilitato_cliente_flessibile(dip, cliente):
        return JsonResponse({
            'ok': False,
            'error': 'Non sei abilitato all\'inserimento ore senza turno precompilato su questo cliente.',
        }, status=403)

    today = timezone.localdate()
    if modalita_giorno == 'data':
        if not data_str:
            return JsonResponse({'ok': False, 'error': 'Seleziona una data valida.'}, status=400)
        try:
            data_turno = date.fromisoformat(data_str)
        except ValueError:
            return JsonResponse({'ok': False, 'error': 'Formato data non valido.'}, status=400)
    else:
        data_turno = today

    import re as _re
    from .utils_ore import parse_ore_input

    # Validazione rigorosa formato ore:minuti (es. 0:30, 1:45, 4:00, 12:15)
    m_hm = _re.match(r'^(\d{1,2}):(\d{2})$', ore_raw)
    if not m_hm:
        return JsonResponse({
            'ok': False,
            'error': 'Inserisci le ore nel formato ore:minuti (es. 4:00 oppure 1:30).',
        }, status=400)

    ore_int = int(m_hm.group(1))
    min_int = int(m_hm.group(2))
    if min_int >= 60 or (ore_int == 0 and min_int == 0) or ore_int > 24 or (ore_int == 24 and min_int > 0):
        return JsonResponse({
            'ok': False,
            'error': 'Durata non valida: i minuti devono essere tra 00 e 59 e il totale tra 0:01 e 24:00.',
        }, status=400)

    ore_dec = parse_ore_input(f"{ore_int}:{min_int:02d}")
    if not ore_dec or ore_dec <= 0:
        return JsonResponse({'ok': False, 'error': 'Inserisci una durata maggiore di 0:00.'}, status=400)

    from .turni_service import registra_ore_inserimento_diretto
    res = registra_ore_inserimento_diretto(
        dipendente=dip,
        cliente=cliente,
        data_turno=data_turno,
        ore_dec=ore_dec,
        note=note,
        source='TELEGRAM',
        notifica_telegram=True,
    )
    status_code = 200 if res.get('ok') else 400
    return JsonResponse(res, status=status_code)
