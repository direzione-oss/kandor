"""
Modulo di Dominio e Servizio Turni per Kandor ERP.
Centralizza la logica di business relativa a:
- Calcolo e validazione delle ore previste per turno/assegnazione
- Registrazione timbrature Geofence GPS (Check-In / Check-Out) con supporto timestamp offline
- Convalida e salvataggio ore per singoli dipendenti e squadre
"""

import logging
from datetime import datetime, date, time, timedelta
from decimal import Decimal
from typing import Optional, Dict, Any, Tuple

from django.utils import timezone
from django.db.models import Q

logger = logging.getLogger('kandor.turni')


def calcola_ore_previste(assign) -> float:
    """
    Calcola le ore previste da contratto o da orario programmato per un'assegnazione turno.
    Restituisce float per confronti numerici.
    """
    if not assign:
        return 0.0

    # 1. Ore contrattuali esplicite sull'assegnazione
    if getattr(assign, 'ore_previste_contratto', None) and assign.ore_previste_contratto > 0:
        return float(assign.ore_previste_contratto)

    # 2. Orario inizio e fine previsti
    ini = getattr(assign, 'orario_inizio_previsto', None)
    fine = getattr(assign, 'orario_fine_previsto', None)
    if ini and fine:
        dummy_date = date(2000, 1, 1)
        dt_ini = datetime.combine(dummy_date, ini)
        dt_fine = datetime.combine(dummy_date, fine)
        if dt_fine < dt_ini:
            dt_fine += timedelta(days=1)
        diff_h = (dt_fine - dt_ini).total_seconds() / 3600.0
        if diff_h > 0:
            return round(diff_h, 2)

    # 3. Fallback sulla programmazione ricorrente del cliente
    cli = getattr(assign, 'cliente', None)
    turno = getattr(assign, 'turno', None)
    if cli and turno and turno.data:
        giorno_sett = turno.data.weekday()  # 0=Lun, ..., 6=Dom
        prog = cli.programmazioni.filter(giorno_settimana=giorno_sett).first()
        if prog:
            if prog.ore_previste and prog.ore_previste > 0:
                return float(prog.ore_previste)
            if prog.orario_inizio and prog.orario_fine:
                dt_i = datetime.combine(date(2000, 1, 1), prog.orario_inizio)
                dt_f = datetime.combine(date(2000, 1, 1), prog.orario_fine)
                if dt_f < dt_i:
                    dt_f += timedelta(days=1)
                return round((dt_f - dt_i).total_seconds() / 3600.0, 2)

    return 0.0


def registra_timbratura_gps(
    dipendente,
    cliente_id: Optional[int] = None,
    assign_id: Optional[int] = None,
    tipo_timbratura: str = 'CHECK_IN',
    lat: Optional[float] = None,
    lon: Optional[float] = None,
    timestamp_rilevato: Optional[datetime] = None,
    source: str = 'WEBAPP',
) -> Dict[str, Any]:
    """
    Registra un evento di timbratura GPS (CHECK_IN o CHECK_OUT) per un dipendente.
    Supporta timestamp retrodatato nativo per sincronizzazioni da modalità offline.
    """
    from .models import Cliente, Squadra, Turno, AssegnazioneTurno, TimeTracking, ProximityLog

    now = timestamp_rilevato or timezone.now()
    today = timezone.localtime(now).date()
    tipo = tipo_timbratura.strip().upper()

    assign = None
    if assign_id and str(assign_id).isdigit():
        assign = AssegnazioneTurno.objects.select_related('cliente', 'turno').filter(pk=int(assign_id)).first()

    if not assign and cliente_id and str(cliente_id).isdigit():
        assign = (
            AssegnazioneTurno.objects.select_related('cliente', 'turno')
            .filter(cliente_id=int(cliente_id), turno__data=today)
            .filter(
                Q(turno__squadra__componenti=dipendente)
                | Q(turno__squadra__caposquadra=dipendente)
                | Q(timetracks__dipendente=dipendente)
            )
            .first()
        )
        if not assign:
            assign = (
                AssegnazioneTurno.objects.select_related('cliente', 'turno')
                .filter(cliente_id=int(cliente_id), turno__data=today)
                .first()
            )

    # Se non esiste ancora un turno programmato oggi per questo cantiere, crealo al volo
    if not assign and cliente_id and str(cliente_id).isdigit():
        target_cli = Cliente.objects.filter(pk=int(cliente_id)).first()
        if target_cli:
            squadra = dipendente.squadre_appartenenza.first() or dipendente.squadre_capitanate.first()
            if not squadra:
                squadra = Squadra.objects.first()
            turno, _ = Turno.objects.get_or_create(
                data=today,
                squadra=squadra,
            )
            ora_inizio = timezone.localtime(now).time().replace(second=0, microsecond=0)
            dt_fine = datetime.combine(today, ora_inizio) + timedelta(hours=2)
            assign, _ = AssegnazioneTurno.objects.get_or_create(
                turno=turno,
                cliente=target_cli,
                defaults={
                    'orario_inizio_previsto': ora_inizio,
                    'orario_fine_previsto': dt_fine.time(),
                    'ore_previste_contratto': Decimal('2.00'),
                    'mansione_svolta': "Timbratura rapida da App Dipendenti",
                }
            )

    if not assign:
        return {
            'ok': False,
            'error': 'Seleziona un cantiere valido per registrare la timbratura GPS.',
        }

    cliente = assign.cliente
    distanza_m = None
    is_near = True

    try:
        if lat is not None and lon is not None:
            lat_f = float(lat)
            lon_f = float(lon)
            if cliente and cliente.latitudine and cliente.longitudine:
                from geopy.distance import geodesic
                distanza_m = int(round(geodesic((lat_f, lon_f), (cliente.latitudine, cliente.longitudine)).meters))
                is_near = distanza_m <= 300
    except Exception as exc:
        logger.warning(f"Errore calcolo distanza geodetica: {exc}")

    # Aggiorna tracciabilità Geofence
    if cliente:
        try:
            if tipo == 'CHECK_IN':
                ProximityLog.objects.update_or_create(
                    dipendente=dipendente,
                    cliente=cliente,
                    defaults={
                        'is_near': is_near,
                        'entered_at': now,
                        'exited_at': None,
                    },
                )
            else:
                prox_obj, _ = ProximityLog.objects.get_or_create(
                    dipendente=dipendente,
                    cliente=cliente,
                    defaults={'is_near': is_near, 'entered_at': now},
                )
                prox_obj.is_near = False
                prox_obj.exited_at = now
                prox_obj.save()
        except Exception:
            pass

    tt, _ = TimeTracking.objects.get_or_create(
        dipendente=dipendente,
        assegnazione=assign,
        defaults={'source': source},
    )
    if lat is not None and lon is not None:
        tt.latitudine = float(lat)
        tt.longitudine = float(lon)

    ora_locale = timezone.localtime(now).strftime('%H:%M')
    gps_badge = f" (📍 GPS verificato a {distanza_m}m dal cantiere)" if distanza_m is not None else " (📍 Timbratura registrata)"

    if tipo == 'CHECK_IN':
        tt.check_in = now
        tt.source = source
        tt.save()
        return {
            'ok': True,
            'message': f"🟢 Check-In registrato alle {ora_locale} presso {cliente.ragione_sociale}{gps_badge}!",
            'ora': ora_locale,
            'tipo': 'CHECK_IN',
            'distanza_m': distanza_m,
            'is_near': is_near,
            'assign_id': assign.id,
        }
    else:
        tt.check_out = now
        tt.source = source
        if not tt.check_in:
            prev_h = calcola_ore_previste(assign)
            tt.check_in = now - timedelta(hours=float(prev_h or 2.0))
        delta_h = max(0.5, round((tt.check_out - tt.check_in).total_seconds() / 3600.0, 1))
        if tt.ore_dichiarate is None:
            tt.ore_dichiarate = Decimal(str(delta_h))
        nota_gps = f"[Geofence {ora_locale}" + (f" - {distanza_m}m]" if distanza_m is not None else "]")
        if nota_gps not in (tt.note or ''):
            tt.note = ((tt.note or '') + ' ' + nota_gps).strip()
        tt.save()
        try:
            assign.dipendenti_esclusi.remove(dipendente)
        except Exception:
            pass
        return {
            'ok': True,
            'message': f"🔴 Check-Out registrato alle {ora_locale} presso {cliente.ragione_sociale} ({tt.ore_dichiarate}h calcolate){gps_badge}!",
            'ora': ora_locale,
            'tipo': 'CHECK_OUT',
            'ore_calcolate': float(tt.ore_dichiarate),
            'distanza_m': distanza_m,
            'is_near': is_near,
            'assign_id': assign.id,
        }


def get_or_create_squadra_individuale(dipendente):
    """
    Restituisce una squadra esclusivamente individuale per il dipendente (senza altri colleghi),
    così che un inserimento diretto Jolly/Sostituto non impatti eventuali squadre multi-operatore.
    """
    from .models import Squadra

    candidate = list(Squadra.objects.filter(caposquadra=dipendente).prefetch_related('componenti'))
    singole = [
        sq for sq in candidate
        if not any(c.pk != dipendente.pk for c in sq.componenti.all())
    ]
    if singole:
        nome_pref = f"SINGOLO {dipendente.cognome} {dipendente.nome}".strip().upper()
        for sq in singole:
            if (sq.nome or '').strip().upper() == nome_pref:
                return sq
        return singole[0]

    nome_singolo = f"SINGOLO {dipendente.cognome} {dipendente.nome}".strip()
    squadra = Squadra.objects.create(
        nome=nome_singolo,
        caposquadra=dipendente,
    )
    squadra.componenti.add(dipendente)
    return squadra


def get_clienti_programmazione_ricorrente_ids(dipendente) -> set:
    """
    Restituisce l'insieme (set) degli ID dei Clienti che hanno in anagrafica
    almeno una ProgrammazioneRicorrente attiva abbinata alla squadra (caposquadra
    o componente) del dipendente selezionato.
    """
    if not dipendente or not getattr(dipendente, 'pk', None):
        return set()

    from .models import ProgrammazioneRicorrente

    today = timezone.localdate()
    ids = (
        ProgrammazioneRicorrente.objects.filter(
            Q(squadra_abituale__caposquadra=dipendente)
            | Q(squadra_abituale__componenti=dipendente)
        )
        .filter(Q(data_fine_contratto__isnull=True) | Q(data_fine_contratto__gte=today))
        .values_list('cliente_id', flat=True)
        .distinct()
    )
    return {cid for cid in ids if cid}


def get_clienti_turni_flessibili_ids(dipendente) -> set:
    """
    Restituisce gli ID dei Clienti sui quali il dipendente è abilitato a registrare
    ore in modalità Turno Flessibile (singolo operatore oppure tramite squadra).
    """
    if not dipendente or not getattr(dipendente, 'pk', None):
        return set()

    from .models import Cliente

    ids = (
        Cliente.objects.filter(
            Q(operatori_turni_flessibili=dipendente)
            | Q(squadre_turni_flessibili__caposquadra=dipendente)
            | Q(squadre_turni_flessibili__componenti=dipendente)
        )
        .values_list('id', flat=True)
        .distinct()
    )
    return {cid for cid in ids if cid}


def is_dipendente_abilitato_cliente_flessibile(dipendente, cliente) -> bool:
    """Verifica se un dipendente è abilitato sui turni flessibili di uno specifico cliente."""
    if not dipendente or not getattr(dipendente, 'pk', None) or not cliente or not getattr(cliente, 'pk', None):
        return False
    return cliente.pk in get_clienti_turni_flessibili_ids(dipendente)


def get_clienti_abbinati_ids(dipendente) -> set:
    """
    Unione degli ID dei clienti abbinati al dipendente tramite programmazione ricorrente
    o tramite abilitazione ai turni flessibili (singoli/squadre).
    """
    return get_clienti_programmazione_ricorrente_ids(dipendente) | get_clienti_turni_flessibili_ids(dipendente)


def registra_ore_inserimento_diretto(
    dipendente,
    cliente,
    data_turno: date,
    ore_dec: Decimal,
    note: str = '',
    source: str = 'TELEGRAM',
    notifica_telegram: bool = True,
) -> Dict[str, Any]:
    """
    Registra ore senza turno precompilato per operatori Jolly/Sostituti oppure per
    operatori abilitati ai Turni Flessibili sullo specifico cliente (singoli o via squadra).
    Crea o riutilizza la squadra individuale, il Turno della data scelta, l'AssegnazioneTurno
    per il cliente selezionato e salva il TimeTracking con precisione ore:minuti.
    """
    from django.db import transaction
    from .models import Turno, AssegnazioneTurno, TimeTracking
    from .utils_ore import format_ore_hhmm, format_ore_estese

    if not dipendente:
        return {'ok': False, 'error': 'Dipendente non valido.'}

    if not cliente:
        return {'ok': False, 'error': 'Seleziona un cliente valido.'}

    is_jolly_sost = bool(getattr(dipendente, 'is_jolly', False) or getattr(dipendente, 'is_sostituto', False))
    is_flex = is_dipendente_abilitato_cliente_flessibile(dipendente, cliente)
    if not is_jolly_sost and not is_flex:
        return {
            'ok': False,
            'error': 'Non sei abilitato a inserire ore senza turno precompilato su questo cliente.',
        }

    if not data_turno:
        return {'ok': False, 'error': 'Seleziona una data valida.'}

    if ore_dec is None or ore_dec <= 0 or ore_dec > Decimal('24.00'):
        return {'ok': False, 'error': 'Inserisci una durata valida tra 0:01 e 24:00 (formato ore:minuti).'}

    ruoli = []
    if getattr(dipendente, 'is_jolly', False):
        ruoli.append('Jolly')
    if getattr(dipendente, 'is_sostituto', False):
        ruoli.append('Sostituto')
    ruolo_lbl = '/'.join(ruoli) if ruoli else 'Turno Flessibile'

    minuti_tot = max(1, int(round(float(ore_dec) * 60)))
    if minuti_tot >= 24 * 60:
        minuti_tot = 23 * 60 + 59
    if 8 * 60 + minuti_tot <= 23 * 60 + 59:
        t_inizio = time(8, 0)
    else:
        t_inizio = time(0, 0)
    t_fine = (datetime.combine(data_turno, t_inizio) + timedelta(minutes=minuti_tot)).time()

    note_clean = (note or '').strip()
    nota_tt = f"Inserimento diretto ({ruolo_lbl})"
    if note_clean:
        nota_tt += f" — {note_clean}"

    with transaction.atomic():
        squadra = get_or_create_squadra_individuale(dipendente)
        turno = Turno.objects.filter(data=data_turno, squadra=squadra).order_by('id').first()
        if not turno:
            turno = Turno.objects.create(data=data_turno, squadra=squadra)

        assign = AssegnazioneTurno.objects.filter(turno=turno, cliente=cliente).first()
        if not assign:
            assign = AssegnazioneTurno.objects.create(
                turno=turno,
                cliente=cliente,
                orario_inizio_previsto=t_inizio,
                orario_fine_previsto=t_fine,
                ore_previste_contratto=ore_dec,
                mansione_svolta=f"Inserimento diretto ({ruolo_lbl})",
            )
        else:
            if (assign.mansione_svolta or '').startswith('Inserimento diretto'):
                assign.orario_inizio_previsto = t_inizio
                assign.orario_fine_previsto = t_fine
                assign.ore_previste_contratto = ore_dec
                assign.save(update_fields=['orario_inizio_previsto', 'orario_fine_previsto', 'ore_previste_contratto'])

        assign.dipendenti_esclusi.remove(dipendente)

        tt, created = TimeTracking.objects.update_or_create(
            dipendente=dipendente,
            assegnazione=assign,
            defaults={
                'ore_dichiarate': ore_dec,
                'source': source,
                'note': nota_tt,
                'is_validated': False,
            },
        )

    ore_hhmm = format_ore_hhmm(ore_dec)
    ore_estese = format_ore_estese(ore_dec)
    data_str = data_turno.strftime('%d/%m/%Y')
    azione = "registrate" if created else "aggiornate"

    if notifica_telegram and getattr(dipendente, 'telegram_chat_id', None):
        try:
            from .utils_kandor_chat import send_telegram_message, get_main_menu
            msg_tg = (
                f"✅ *Inserimento Diretto Completato!*\n\n"
                f"🏢 Cliente: *{cliente.ragione_sociale}*\n"
                f"📅 Data: *{data_str}*\n"
                f"⏱ Ore {azione}: *{ore_hhmm}* ({ore_estese})"
            )
            if note_clean:
                msg_tg += f"\n📝 Note: _{note_clean}_"
            msg_tg += "\n\nLe ore sono state inviate all'ufficio per la validazione. 👍"
            send_telegram_message(
                dipendente.telegram_chat_id,
                msg_tg,
                reply_markup=get_main_menu(dipendente),
            )
        except Exception as exc:
            logger.warning(f"Errore invio conferma Telegram inserimento diretto: {exc}")

    return {
        'ok': True,
        'created': created,
        'timetracking_id': tt.id,
        'assegnazione_id': assign.id,
        'cliente_nome': cliente.ragione_sociale,
        'data_str': data_str,
        'data_iso': data_turno.isoformat(),
        'ore_hhmm': ore_hhmm,
        'ore_estese': ore_estese,
        'ore_decimali': float(ore_dec),
        'note': note_clean,
        'message': f"✅ Ore {azione}: {ore_hhmm} ({ore_estese}) presso {cliente.ragione_sociale} il {data_str}.",
    }
