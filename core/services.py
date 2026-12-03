from datetime import datetime, date, timedelta
from django.db.models import Q
from geopy.distance import geodesic
from django.utils import timezone
from .models import Dipendente, AssegnazioneTurno, ProgrammazioneRicorrente, RichiestaStraordinaria, Turno, Squadra

def genera_turni_automatici(days=365):
    """
    Genera i turni per i prossimi 'days' giorni (default 12 mesi = 365)
    basandosi sulla ProgrammazioneRicorrente con query bulk ottimizzate.
    Rispetta le date di inizio/fine contratto.
    Ritorna il numero di assegnazioni create.
    """
    from .signals import _genera_turni_singola_programmazione

    count = 0
    programmazioni = (
        ProgrammazioneRicorrente.objects
        .filter(squadra_abituale__isnull=False)
        .select_related('squadra_abituale__caposquadra', 'cliente', 'mezzo_abituale', 'qualifica_richiesta')
        .prefetch_related('squadra_abituale__componenti')
    )
    for prog in programmazioni:
        count += _genera_turni_singola_programmazione(prog, days=days)
    return count

def _is_qualifica_compatibile(qualifica_richiesta, dip_qualifiche_nomi):
    """Verifica se le qualifiche del dipendente sono compatibili con la qualifica richiesta (anche per affinità, es. PULIZIA / ADD PULIZIE)."""
    if not qualifica_richiesta:
        return True
    req_nome = (getattr(qualifica_richiesta, 'nome', str(qualifica_richiesta)) or '').upper().strip()
    if not req_nome:
        return True
    dip_upper = [q.upper().strip() for q in dip_qualifiche_nomi]
    if req_nome in dip_upper:
        return True
    # Gruppi di affinità semantica presenti in anagrafica
    radici = ['PULIZI', 'PORTIN', 'RECEPTION', 'IMPIEG', 'MAGAZZIN', 'GIARDIN', 'MANUTEN']
    for rad in radici:
        if rad in req_nome and any(rad in dq for dq in dip_upper):
            return True
    return False


def trova_sostituti(cliente, data, ora_inizio, ora_fine, escludi_dipendenti_ids=None, qualifica_richiesta=None, escludi_richiesta_id=None, includi_tutti_attivi=False):
    """
    Trova l'elenco dei dipendenti pronti a sostituire (stato='ATTIVO').
    Include ANCHE i dipendenti già impegnati in un altro turno nella stessa fascia oraria
    (segnalando l'impegno concomitante ma permettendone comunque la selezione/forzatura,
    poiché possono svolgere il cantiere in un orario diverso) e quelli senza Telegram.
    Filtri di esclusione:
    1. Componenti già presenti nello stesso turno / dipendente assente (escludi_dipendenti_ids)
    2. Dipendenti in Ferie/Malattia/Permesso (non rifiutata) sovrapposta in quella data/orario
    """
    from .models import Assenza, RichiestaSostituzione

    # 1. Filtro Dipendenti Attivi (se includi_tutti_attivi=True mostra anche chi non ha il flag is_sostituto in anagrafica)
    if includi_tutti_attivi:
        candidati = Dipendente.objects.filter(stato='ATTIVO').prefetch_related('qualifiche')
    else:
        candidati = Dipendente.objects.filter(stato='ATTIVO', is_sostituto=True).prefetch_related('qualifiche')

    escludi_set = set(escludi_dipendenti_ids or [])

    # 2. Escludi Assenze (non rifiutate) che coprono la data e l'orario del turno
    data_check = data.date() if isinstance(data, datetime) else data

    assenze_giorno = Assenza.objects.filter(
        data_inizio__lte=data_check,
        data_fine__gte=data_check
    ).exclude(stato_approvazione='RIFIUTATA')

    for ass in assenze_giorno:
        # Se l'assenza ha orario specifico (es. permesso orario), verifica sovrapposizione col turno
        if ass.ora_inizio and ass.ora_fine and ora_inizio and ora_fine:
            if ass.ora_fine <= ora_inizio or ass.ora_inizio >= ora_fine:
                continue  # Il permesso non si sovrappone all'orario del turno
        escludi_set.add(ass.dipendente_id)

    # 3. Rileva (SENZA escludere!) chi ha già un turno sovrapposto nello stesso orario,
    #    così l'amministrazione può comunque selezionarlo/forzarlo se gestisce il lavoro in altro orario
    impegni_map = {}
    assegnazioni_concomitanti = AssegnazioneTurno.objects.filter(
        turno__data=data_check
    ).select_related('turno__squadra', 'cliente').prefetch_related('turno__squadra__componenti', 'dipendenti_esclusi')

    if ora_inizio and ora_fine:
        assegnazioni_concomitanti = assegnazioni_concomitanti.filter(
            orario_inizio_previsto__lt=ora_fine,
            orario_fine_previsto__gt=ora_inizio
        )

    for a_conc in assegnazioni_concomitanti:
        sq = a_conc.turno.squadra if a_conc.turno else None
        if not sq:
            continue
        esclusi_turno_ids = {d.id for d in a_conc.dipendenti_esclusi.all()}
        ora_s = ""
        if a_conc.orario_inizio_previsto and a_conc.orario_fine_previsto:
            ora_s = f"{a_conc.orario_inizio_previsto.strftime('%H:%M')}-{a_conc.orario_fine_previsto.strftime('%H:%M')} "
        cli_s = a_conc.cliente.ragione_sociale if a_conc.cliente else "Altro turno"
        label_imp = f"{ora_s}{cli_s}".strip()

        if sq.caposquadra_id and sq.caposquadra_id not in esclusi_turno_ids:
            impegni_map.setdefault(sq.caposquadra_id, [])
            if label_imp not in impegni_map[sq.caposquadra_id]:
                impegni_map[sq.caposquadra_id].append(label_imp)
        for comp in sq.componenti.all():
            if comp.id not in esclusi_turno_ids:
                impegni_map.setdefault(comp.id, [])
                if label_imp not in impegni_map[comp.id]:
                    impegni_map[comp.id].append(label_imp)

    # 4. Rileva (SENZA escludere!) chi è già assegnato come sostituto in un'altra sostituzione sovrapposta
    sost_concomitanti = RichiestaSostituzione.objects.filter(
        assegnazione_originale__turno__data=data_check,
        stato__in=['INVIATA', 'ACCETTATA', 'COMPLETATA'],
        sostituto__isnull=False
    ).select_related('assegnazione_originale__cliente')
    if escludi_richiesta_id:
        sost_concomitanti = sost_concomitanti.exclude(pk=escludi_richiesta_id)
    if ora_inizio and ora_fine:
        sost_concomitanti = sost_concomitanti.filter(
            assegnazione_originale__orario_inizio_previsto__lt=ora_fine,
            assegnazione_originale__orario_fine_previsto__gt=ora_inizio
        )
    for sc in sost_concomitanti:
        ao = sc.assegnazione_originale
        ora_s = ""
        if ao and ao.orario_inizio_previsto and ao.orario_fine_previsto:
            ora_s = f"{ao.orario_inizio_previsto.strftime('%H:%M')}-{ao.orario_fine_previsto.strftime('%H:%M')} "
        cli_s = ao.cliente.ragione_sociale if (ao and ao.cliente) else "Sostituzione"
        label_imp = f"Sost. {ora_s}{cli_s}".strip()
        impegni_map.setdefault(sc.sostituto_id, [])
        if label_imp not in impegni_map[sc.sostituto_id]:
            impegni_map[sc.sostituto_id].append(label_imp)

    if escludi_set:
        candidati = candidati.exclude(id__in=escludi_set)

    # 5. Calcolo Distanza, Compatibilità Qualifica, Smart Score IA e Ranking Predittivo
    from django.db.models import Count, Sum
    from .models import TimeTracking
    from .ai_engine import calcola_smart_score_sostituto, verifica_idoneita_dipendente_per_cliente

    risultati = []
    coord_cliente = (cliente.latitudine, cliente.longitudine) if cliente else (None, None)
    has_client_coords = coord_cliente[0] is not None and coord_cliente[1] is not None

    candidati_list = list(candidati)
    candidati_ids = [d.id for d in candidati_list]

    # Statistiche storiche in bulk (presenze da questo cliente + ore settimana corrente)
    presenze_map = {}
    if cliente and candidati_ids:
        qs_pres = (
            TimeTracking.objects.filter(
                dipendente_id__in=candidati_ids,
                assegnazione__cliente=cliente,
            )
            .values('dipendente_id')
            .annotate(cnt=Count('id'))
        )
        for row in qs_pres:
            presenze_map[row['dipendente_id']] = row['cnt']

    start_week = data_check - timedelta(days=data_check.weekday())
    end_week = start_week + timedelta(days=6)
    ore_sett_map = {}
    if candidati_ids:
        qs_ore = (
            TimeTracking.objects.filter(
                dipendente_id__in=candidati_ids,
                assegnazione__turno__data__gte=start_week,
                assegnazione__turno__data__lte=end_week,
            )
            .values('dipendente_id')
            .annotate(tot=Sum('ore_dichiarate'))
        )
        for row in qs_ore:
            ore_sett_map[row['dipendente_id']] = float(row['tot'] or 0.0)

    # Tasso di accettazione sostituzioni storiche e corsi dipendenti in bulk
    accettate_map = {}
    inviate_map = {}
    corsi_dip_map = {}
    if candidati_ids:
        from .models import CorsoDipendente
        for rs in RichiestaSostituzione.objects.filter(sostituto_id__in=candidati_ids).values('sostituto_id', 'stato'):
            sid = rs['sostituto_id']
            inviate_map[sid] = inviate_map.get(sid, 0) + 1
            if rs['stato'] in ('ACCETTATA', 'COMPLETATA'):
                accettate_map[sid] = accettate_map.get(sid, 0) + 1
        for cd in CorsoDipendente.objects.filter(dipendente_id__in=candidati_ids).select_related('corso'):
            corsi_dip_map.setdefault(cd.dipendente_id, {})[cd.corso.nome] = cd

    for dip in candidati_list:
        distanza = float('inf')
        coord_dip = (dip.latitudine, dip.longitudine)

        if has_client_coords and coord_dip[0] is not None and coord_dip[1] is not None:
            try:
                distanza = geodesic(coord_dip, coord_cliente).km
            except Exception:
                distanza = float('inf')

        skills = [q.nome for q in dip.qualifiche.all()]
        compatibile = _is_qualifica_compatibile(qualifica_richiesta, skills)

        presenze_cli = presenze_map.get(dip.id, 0)
        ore_sett = ore_sett_map.get(dip.id, 0.0)
        tot_inv = inviate_map.get(dip.id, 0)
        tasso_acc = (accettate_map.get(dip.id, 0) / tot_inv) if tot_inv > 0 else None

        idoneita_ok, idoneita_avvisi = verifica_idoneita_dipendente_per_cliente(
            dip, cliente, data_riferimento=data_check, corsi_dip_map=corsi_dip_map
        )
        ai_score, ai_motivi = calcola_smart_score_sostituto(
            dipendente=dip,
            cliente=cliente,
            data_turno=data_check,
            distanza_km=distanza,
            qualifica_compatibile=compatibile,
            presenze_cliente=presenze_cli,
            ore_settimana=ore_sett,
            tasso_accettazione=tasso_acc,
            conformita_ok=idoneita_ok,
            motivi_non_conformita=idoneita_avvisi,
        )
        motivi_completi = list(ai_motivi)
        for avv in idoneita_avvisi:
            if f"⚠️ {avv}" not in motivi_completi and avv not in motivi_completi:
                motivi_completi.append(f"⚠️ {avv}")

        impegni_dip = impegni_map.get(dip.id, [])
        if impegni_dip:
            motivi_completi.append(f"🕒 Già in turno ({', '.join(impegni_dip)}) — gestibile in altro orario")

        risultati.append({
            'dipendente': dip,
            'distanza_km': distanza,
            'skills': skills,
            'qualifica_compatibile': compatibile,
            'ai_score': ai_score,
            'ai_motivi': motivi_completi,
            'presenze_cliente': presenze_cli,
            'ore_settimana': round(ore_sett, 1),
            'conformita_ok': idoneita_ok,
            'occupato_fascia': bool(impegni_dip),
            'impegni_concomitanti': impegni_dip,
            'is_sostituto_anagrafica': bool(dip.is_sostituto),
        })

    # Ordina: prima chi ha flag is_sostituto, poi qualifica compatibile, poi AI Smart Score decrescente, distanza crescente e cognome/nome
    risultati.sort(key=lambda x: (
        0 if x['is_sostituto_anagrafica'] else 1,
        0 if x['qualifica_compatibile'] else 1,
        -x['ai_score'],
        x['distanza_km'],
        (x['dipendente'].cognome or '').upper(),
        (x['dipendente'].nome or '').upper()
    ))

    return risultati


# Manteniamo compatibilità con il vecchio nome
trova_jolly = trova_sostituti


def crea_richiesta_sostituzione(assegnazione, dipendente_assente, motivo, note='', auto_invia=False):
    """
    Crea una richiesta di sostituzione:
    1. Calcola lista sostituti pronti a sostituire (is_sostituto=True) e liberi nel turno
    2. Crea RichiestaSostituzione con stato APERTA (così l'Amministrazione può scegliere
       chi assegnare o a chi inviare la notifica)
    3. Se presente un Responsabile Area con Telegram, gli invia notifica informativa.
    """
    from .models import ResponsabileArea, RichiestaSostituzione
    import requests
    from django.conf import settings

    cliente = assegnazione.cliente
    turno = assegnazione.turno
    squadra = turno.squadra

    # Trova qualifica richiesta (se esiste programmazione collegata)
    qualifica = None
    if assegnazione.programmazione_feriale and assegnazione.programmazione_feriale.qualifica_richiesta:
        qualifica = assegnazione.programmazione_feriale.qualifica_richiesta

    # Escludi i componenti attivi di questo stesso turno e il dipendente assente
    esclusi_turno_ids = set(assegnazione.dipendenti_esclusi.values_list('id', flat=True))
    componenti_ids = [dipendente_assente.id]
    if squadra:
        for cid in squadra.componenti.values_list('id', flat=True):
            if cid not in esclusi_turno_ids and cid not in componenti_ids:
                componenti_ids.append(cid)
        if squadra.caposquadra_id and squadra.caposquadra_id not in esclusi_turno_ids and squadra.caposquadra_id not in componenti_ids:
            componenti_ids.append(squadra.caposquadra_id)

    sostituti = trova_sostituti(
        cliente=cliente,
        data=turno.data,
        ora_inizio=assegnazione.orario_inizio_previsto,
        ora_fine=assegnazione.orario_fine_previsto,
        escludi_dipendenti_ids=componenti_ids,
        qualifica_richiesta=qualifica
    )

    sostituti_ids = [s['dipendente'].id for s in sostituti]

    # Trova Responsabile Area
    ra = None
    try:
        ra = ResponsabileArea.objects.filter(squadre=squadra).first()
    except Exception:
        pass

    # Crea la richiesta in stato APERTA (pronta per la selezione da parte dell'Amministrazione)
    richiesta = RichiestaSostituzione.objects.create(
        assegnazione_originale=assegnazione,
        dipendente_assente=dipendente_assente,
        motivo_assenza=motivo,
        responsabile_area=ra,
        stato='APERTA',
        sostituti_candidati=sostituti_ids,
        note=note,
    )

    # Notifica Responsabile Area via Telegram se configurato
    if ra and ra.dipendente.telegram_chat_id:
        bot_token = getattr(settings, 'TELEGRAM_BOT_TOKEN', '')
        if bot_token:
            primo_sost = sostituti[0] if sostituti else None
            sost_info = ''
            if primo_sost:
                dist = f"{primo_sost['distanza_km']:.1f} km" if primo_sost['distanza_km'] != float('inf') else "N/D"
                sost_info = f"\nPrimo sostituto proposto: {primo_sost['dipendente']} ({dist})"

            msg = (
                f"⚠️ RICHIESTA SOSTITUZIONE\n"
                f"Dipendente: {dipendente_assente} ({motivo})\n"
                f"Turno: {turno.data.strftime('%d/%m/%Y')} - "
                f"{assegnazione.orario_inizio_previsto.strftime('%H:%M')}-"
                f"{assegnazione.orario_fine_previsto.strftime('%H:%M')}\n"
                f"Cliente: {cliente.ragione_sociale}\n"
                f"Squadra: {squadra.nome}"
                f"{sost_info}\n\n"
                f"Candidati liberi disponibili: {len(sostituti)}"
            )

            keyboard = {
                "inline_keyboard": [[
                    {"text": "✅ Approva", "callback_data": f"approva_sost_{richiesta.pk}"},
                    {"text": "❌ Rifiuta", "callback_data": f"rifiuta_sost_ra_{richiesta.pk}"}
                ]]
            }

            try:
                import json
                requests.post(
                    f"https://api.telegram.org/bot{bot_token}/sendMessage",
                    json={
                        "chat_id": ra.dipendente.telegram_chat_id,
                        "text": msg,
                        "reply_markup": json.dumps(keyboard)
                    },
                    timeout=10
                )
            except Exception:
                pass
    elif auto_invia:
        richiesta.stato = 'APPROVATA_RA'
        richiesta.approvata_ra_il = timezone.now()
        richiesta.save()
        approva_e_invia_sostituto(richiesta.pk)

    return richiesta


def approva_e_invia_sostituto(richiesta_id):
    """
    Dopo approvazione del RA, invia la richiesta al sostituto corrente nella coda.
    Include: cliente, turno, orari, compagni di squadra con contatti.
    """
    from .models import RichiestaSostituzione, Dipendente
    import requests, json
    from django.conf import settings
    
    try:
        richiesta = RichiestaSostituzione.objects.get(pk=richiesta_id)
    except RichiestaSostituzione.DoesNotExist:
        return None
    
    candidati = richiesta.sostituti_candidati
    idx = richiesta.sostituto_corrente_idx
    
    if idx >= len(candidati):
        richiesta.stato = 'ANNULLATA'
        richiesta.note += '\nNessun sostituto disponibile ha accettato.'
        richiesta.save()
        return None
    
    sostituto_id = candidati[idx]
    try:
        sostituto = Dipendente.objects.get(pk=sostituto_id)
    except Dipendente.DoesNotExist:
        # Passa al successivo
        richiesta.sostituto_corrente_idx = idx + 1
        richiesta.save()
        return approva_e_invia_sostituto(richiesta_id)
    
    richiesta.sostituto = sostituto
    richiesta.stato = 'INVIATA'
    richiesta.inviata_sostituto_il = timezone.now()
    
    # Calcola distanza
    assegnazione = richiesta.assegnazione_originale
    cliente = assegnazione.cliente
    if sostituto.latitudine and sostituto.longitudine and cliente.latitudine and cliente.longitudine:
        richiesta.distanza_km = geodesic(
            (sostituto.latitudine, sostituto.longitudine),
            (cliente.latitudine, cliente.longitudine)
        ).km
    
    richiesta.save()
    
    # Prepara info compagni di squadra
    squadra = assegnazione.turno.squadra
    compagni = []
    if squadra:
        for comp in squadra.componenti.exclude(id=richiesta.dipendente_assente.id):
            tel = comp.telefono or 'N/D'
            compagni.append(f"  • {comp.nome} {comp.cognome} (tel: {tel})")
        if squadra.caposquadra and squadra.caposquadra.id != richiesta.dipendente_assente.id:
            tel = squadra.caposquadra.telefono or 'N/D'
            compagni.append(f"  • {squadra.caposquadra.nome} {squadra.caposquadra.cognome} (Caposquadra, tel: {tel})")
    
    compagni_str = '\n'.join(compagni) if compagni else '  Nessun compagno'
    dist_str = f"{richiesta.distanza_km:.1f} km" if richiesta.distanza_km else "N/D"
    
    msg = (
        f"🔔 RICHIESTA DI SOSTITUZIONE\n\n"
        f"📍 Cliente: {cliente.ragione_sociale}\n"
        f"📫 Indirizzo: {cliente.indirizzo_sede}\n"
        f"📅 Data: {assegnazione.turno.data.strftime('%d/%m/%Y')}\n"
        f"🕐 Orario: {assegnazione.orario_inizio_previsto.strftime('%H:%M')}-"
        f"{assegnazione.orario_fine_previsto.strftime('%H:%M')}\n"
        f"📏 Distanza da casa tua: {dist_str}\n\n"
        f"👥 Squadra: {squadra.nome if squadra else 'N/D'}\n"
        f"Compagni:\n{compagni_str}\n\n"
        f"⏰ Hai 1 ora per rispondere."
    )
    
    # Invia via Telegram (se il sostituto NON ha Telegram, conferma direttamente dall'Ufficio senza restare bloccato in attesa)
    if sostituto.telegram_chat_id:
        bot_token = getattr(settings, 'TELEGRAM_BOT_TOKEN', '')
        if bot_token:
            keyboard = {
                "inline_keyboard": [[
                    {"text": "✅ Accetto", "callback_data": f"accetta_sost_{richiesta.pk}"},
                    {"text": "❌ Rifiuto", "callback_data": f"rifiuta_sost_{richiesta.pk}"}
                ]]
            }
            try:
                requests.post(
                    f"https://api.telegram.org/bot{bot_token}/sendMessage",
                    json={
                        "chat_id": sostituto.telegram_chat_id,
                        "text": msg,
                        "reply_markup": json.dumps(keyboard)
                    },
                    timeout=10
                )
            except Exception:
                pass
    else:
        res_uff = assegna_sostituto_da_ufficio(
            richiesta.pk,
            sostituto_id=sostituto.pk,
            applica_a_periodo=False,
        )
        if res_uff.get('ok') and res_uff.get('richiesta'):
            return res_uff['richiesta']
    
    return richiesta


def gestisci_risposta_sostituto(richiesta_id, accettato):
    """
    Gestisce la risposta del sostituto.
    Se accettato: assegna al turno, stato COMPLETATA.
    Se rifiutato/scaduto: passa al prossimo sostituto.
    """
    from .models import RichiestaSostituzione
    
    try:
        richiesta = RichiestaSostituzione.objects.get(pk=richiesta_id)
    except RichiestaSostituzione.DoesNotExist:
        return None
    
    richiesta.risposta_sostituto_il = timezone.now()
    
    if accettato:
        richiesta.stato = 'COMPLETATA'
        richiesta.save()
        
        # Notifica il RA e l'admin
        _notifica_completamento(richiesta)
        return richiesta
    else:
        richiesta.stato = 'RIFIUTATA'
        richiesta.sostituto_corrente_idx += 1
        richiesta.sostituto = None
        richiesta.save()
        
        # Prova il prossimo sostituto
        return approva_e_invia_sostituto(richiesta.pk)


def verifica_timeout_sostituzioni():
    """
    Da chiamare periodicamente (es. ogni 15 min via cron/management command).
    Verifica le richieste INVIATA con timeout > 1h e passa al sostituto successivo.
    """
    from .models import RichiestaSostituzione
    
    scadenza = timezone.now() - timedelta(hours=1)
    richieste_scadute = RichiestaSostituzione.objects.filter(
        stato='INVIATA',
        inviata_sostituto_il__lt=scadenza
    )
    
    for richiesta in richieste_scadute:
        richiesta.stato = 'SCADUTA'
        richiesta.sostituto_corrente_idx += 1
        richiesta.sostituto = None
        richiesta.save()
        approva_e_invia_sostituto(richiesta.pk)


def _notifica_completamento(richiesta):
    """Notifica il RA e l'admin che la sostituzione è stata accettata."""
    import requests, json
    from django.conf import settings
    
    bot_token = getattr(settings, 'TELEGRAM_BOT_TOKEN', '')
    if not bot_token:
        return
    
    assegnazione = richiesta.assegnazione_originale
    msg = (
        f"✅ SOSTITUZIONE CONFERMATA\n\n"
        f"Sostituto: {richiesta.sostituto}\n"
        f"Cliente: {assegnazione.cliente.ragione_sociale}\n"
        f"Data: {assegnazione.turno.data.strftime('%d/%m/%Y')}\n"
        f"Orario: {assegnazione.orario_inizio_previsto.strftime('%H:%M')}-"
        f"{assegnazione.orario_fine_previsto.strftime('%H:%M')}\n"
        f"Sostituisce: {richiesta.dipendente_assente} ({richiesta.motivo_assenza})"
    )
    
    # Notifica RA
    if richiesta.responsabile_area and richiesta.responsabile_area.dipendente.telegram_chat_id:
        try:
            requests.post(
                f"https://api.telegram.org/bot{bot_token}/sendMessage",
                json={"chat_id": richiesta.responsabile_area.dipendente.telegram_chat_id, "text": msg},
                timeout=10
            )
        except Exception:
            pass
    
    # Notifica Titolari
    notifica_titolari(f"✅ Sostituzione confermata: {richiesta.sostituto} copre {richiesta.dipendente_assente} "
                      f"({assegnazione.cliente.ragione_sociale} - {assegnazione.turno.data.strftime('%d/%m')})")


def notifica_nuovo_messaggio(dipendente, testo=None, foto_url=None):
    """Notifica via Telegram SOLO i Responsabili (Titolari, Responsabili Area) e il Gestionale su PC (Admin).
    I dipendenti comuni NON ricevono i messaggi inviati da altri dipendenti.
    """
    import requests
    from django.conf import settings
    from .models import Dipendente, Titolare, ResponsabileArea

    bot_token = getattr(settings, 'TELEGRAM_BOT_TOKEN', '')
    if not bot_token:
        return

    # Ignora comandi automatici del bot
    if testo and testo.startswith('/'):
        return

    anteprima = (testo or '📷 Foto')[:120]
    if testo and len(testo) > 120:
        anteprima += '…'

    msg = (
        f"💬 <b>Nuovo messaggio da {dipendente}</b>\n"
        f"{anteprima}\n\n"
        f"🔗 <a href='https://kandor.187.126.30.207.sslip.io/chat-simulator/'>Rispondi nel Centro Messaggi</a>"
    )

    chat_ids = set()

    # 1. Admin Telegram (Gestionale PC)
    admin_chat_id = getattr(settings, 'TELEGRAM_ADMIN_CHAT_ID', None)
    if admin_chat_id:
        chat_ids.add(str(admin_chat_id))

    # 2. Titolari con notifiche attive
    try:
        for titolare in Titolare.objects.filter(notifiche_attive=True):
            cid = titolare.get_chat_id()
            if cid:
                chat_ids.add(str(cid))
    except Exception:
        pass

    # 3. Responsabili Area con Telegram collegato
    try:
        for ra in ResponsabileArea.objects.select_related('dipendente').filter(
            dipendente__telegram_chat_id__isnull=False
        ).exclude(dipendente__telegram_chat_id=''):
            if ra.dipendente and ra.dipendente.pk != dipendente.pk:
                chat_ids.add(str(ra.dipendente.telegram_chat_id))
    except Exception:
        pass

    # 4. Dipendenti attivi con flag riceve_notifiche_messaggi (RIC.NOT.) abilitato
    try:
        for ref in Dipendente.objects.filter(
            stato='ATTIVO',
            riceve_notifiche_messaggi=True,
            telegram_chat_id__isnull=False
        ).exclude(telegram_chat_id='').exclude(pk=dipendente.pk):
            chat_ids.add(str(ref.telegram_chat_id))
    except Exception:
        pass

    for chat_id in chat_ids:
        try:
            requests.post(
                f"https://api.telegram.org/bot{bot_token}/sendMessage",
                json={"chat_id": chat_id, "text": msg, "parse_mode": "HTML"},
                timeout=5
            )
        except Exception:
            pass



def notifica_titolari(messaggio, solo_attivi=True):
    """Invia un messaggio Telegram a tutti i titolari configurati."""
    import requests
    from django.conf import settings
    from .models import Titolare
    
    bot_token = getattr(settings, 'TELEGRAM_BOT_TOKEN', '')
    if not bot_token:
        return
    
    qs = Titolare.objects.filter(notifiche_attive=True) if solo_attivi else Titolare.objects.all()
    
    for titolare in qs:
        chat_id = titolare.get_chat_id()
        if not chat_id:
            continue
        try:
            requests.post(
                f"https://api.telegram.org/bot{bot_token}/sendMessage",
                json={"chat_id": chat_id, "text": messaggio, "parse_mode": "HTML"},
                timeout=10
            )
        except Exception:
            pass


def notifica_titolari_sostituzione_fallita(richiesta):
    """Alert ai titolari quando tutti i sostituti disponibili hanno rifiutato."""
    assegnazione = richiesta.assegnazione_originale
    msg = (
        f"🚨 <b>ALERT: TURNO SCOPERTO</b>\n\n"
        f"Assente: {richiesta.dipendente_assente} ({richiesta.motivo_assenza})\n"
        f"Cliente: {assegnazione.cliente.ragione_sociale}\n"
        f"Data: {assegnazione.turno.data.strftime('%d/%m/%Y')}\n"
        f"Orario: {assegnazione.orario_inizio_previsto.strftime('%H:%M') if assegnazione.orario_inizio_previsto else '?'}"
        f"-{assegnazione.orario_fine_previsto.strftime('%H:%M') if assegnazione.orario_fine_previsto else '?'}\n\n"
        f"❌ Nessun sostituto disponibile. Intervento manuale richiesto."
    )
    notifica_titolari(msg)


def get_richieste_sostituzione_per_assenza(assenza):
    """Restituisce tutte le RichiestaSostituzione attive collegate al dipendente e al periodo dell'assenza."""
    from .models import RichiestaSostituzione
    qs = RichiestaSostituzione.objects.filter(
        dipendente_assente=assenza.dipendente,
        assegnazione_originale__turno__data__gte=assenza.data_inizio,
        assegnazione_originale__turno__data__lte=assenza.data_fine,
        stato__in=['APERTA', 'APPROVATA_RA', 'INVIATA', 'ACCETTATA', 'COMPLETATA']
    ).select_related('assegnazione_originale__cliente', 'assegnazione_originale__turno', 'sostituto').order_by('assegnazione_originale__turno__data', 'assegnazione_originale__orario_inizio_previsto')
    return list(qs)


def avvia_sostituzione_per_assenza(assenza):
    """
    Esegue la procedura di sostituzione per un'assenza già AVVALATA dall'amministrazione.
    Trova i turni scoperti nel periodo dell'assenza e crea una RichiestaSostituzione (in stato APERTA)
    per ciascun turno non ancora coperto.
    """
    if assenza.stato_approvazione != 'APPROVATA':
        return 0

    from .models import Assenza, AssegnazioneTurno, Squadra, RichiestaSostituzione
    from django.db.models import Q
    import datetime

    # Evita ricorsione via signal usando update() atomico
    if not assenza.is_processed:
        Assenza.objects.filter(pk=assenza.pk).update(is_processed=True)
        assenza.is_processed = True

    dip = assenza.dipendente
    squadre = Squadra.objects.filter(Q(componenti=dip) | Q(caposquadra=dip)).distinct()

    if not squadre.exists():
        return 0

    totale_create = 0
    data = assenza.data_inizio
    while data <= assenza.data_fine:
        assegnazioni = AssegnazioneTurno.objects.filter(
            turno__data=data,
            turno__squadra__in=squadre
        ).select_related('turno', 'turno__squadra', 'cliente').prefetch_related('dipendenti_esclusi')

        for a in assegnazioni:
            # Se il dipendente era già escluso da questo turno, non serve sostituirlo
            if any(d.id == dip.id for d in a.dipendenti_esclusi.all()):
                continue

            # Se è un permesso ad ore, verifica eventuale sovrapposizione oraria
            if assenza.ora_inizio and assenza.ora_fine and a.orario_inizio_previsto and a.orario_fine_previsto:
                if a.orario_fine_previsto <= assenza.ora_inizio or a.orario_inizio_previsto >= assenza.ora_fine:
                    continue  # Il permesso non copre l'orario del turno

            gia_pres = RichiestaSostituzione.objects.filter(
                assegnazione_originale=a,
                dipendente_assente=dip,
                stato__in=['APERTA', 'APPROVATA_RA', 'INVIATA', 'ACCETTATA', 'COMPLETATA']
            ).exists()

            if not gia_pres:
                try:
                    orario_str = f" ({assenza.get_orario_display()})" if assenza.ora_inizio else ""
                    crea_richiesta_sostituzione(
                        a, dip, assenza.tipo,
                        f"Avvallata da Amministrazione — {assenza.tipo}{orario_str}",
                        auto_invia=False
                    )
                    totale_create += 1
                except Exception as e:
                    print(f"[Avvallo Assenza] Errore sostituzione per {a.pk}: {e}")

        data += datetime.timedelta(days=1)

    return totale_create


def assegna_sostituto_da_ufficio(richiesta_id, sostituto_id=None, applica_a_periodo=False, richieste_ids=None):
    """
    Permette all'Amministrazione di confermare direttamente dall'ufficio il sostituto
    (sia scegliendo un candidato dalla lista — anche se impegnato in altro turno o senza Telegram —
    sia confermando il sostituto già in attesa se il dipendente non riesce a rispondere su Telegram).
    Supporta la selezione puntuale dei giorni tramite richieste_ids (es. solo 11/11, 12/11, 13/11)
    oppure applica_a_periodo=True per l'intero periodo dell'assenza.
    """
    from .models import RichiestaSostituzione, Dipendente, Assenza, TimeTracking
    from decimal import Decimal
    import requests
    from django.conf import settings

    try:
        richiesta = RichiestaSostituzione.objects.select_related(
            'assegnazione_originale__cliente',
            'assegnazione_originale__turno__squadra',
            'dipendente_assente',
            'sostituto'
        ).get(pk=richiesta_id)
    except RichiestaSostituzione.DoesNotExist:
        return {'ok': False, 'error': 'Richiesta di sostituzione non trovata'}

    if sostituto_id:
        try:
            sostituto = Dipendente.objects.get(pk=sostituto_id)
        except Dipendente.DoesNotExist:
            return {'ok': False, 'error': 'Sostituto selezionato non trovato'}
    elif richiesta.sostituto:
        sostituto = richiesta.sostituto
    else:
        return {'ok': False, 'error': 'Seleziona il sostituto da confermare'}

    # Elenco delle richieste da completare (giorni selezionati puntualmente o intero periodo)
    richieste_target = [richiesta]
    clean_req_ids = []
    if isinstance(richieste_ids, list):
        clean_req_ids = [int(x) for x in richieste_ids if str(x).isdigit()]
    if clean_req_ids:
        qs_sel = RichiestaSostituzione.objects.filter(
            pk__in=clean_req_ids,
            dipendente_assente=richiesta.dipendente_assente,
        ).select_related(
            'assegnazione_originale__cliente',
            'assegnazione_originale__turno__squadra',
            'dipendente_assente'
        ).order_by('assegnazione_originale__turno__data')
        if qs_sel.exists():
            richieste_target = list(qs_sel)
    elif applica_a_periodo:
        data_turno = richiesta.assegnazione_originale.turno.data
        assenza_collegata = Assenza.objects.filter(
            dipendente=richiesta.dipendente_assente,
            data_inizio__lte=data_turno,
            data_fine__gte=data_turno
        ).exclude(stato_approvazione='RIFIUTATA').order_by('-id').first()
        if assenza_collegata:
            if assenza_collegata.stato_approvazione == 'APPROVATA':
                avvia_sostituzione_per_assenza(assenza_collegata)
            altre = RichiestaSostituzione.objects.filter(
                dipendente_assente=richiesta.dipendente_assente,
                assegnazione_originale__turno__data__gte=assenza_collegata.data_inizio,
                assegnazione_originale__turno__data__lte=assenza_collegata.data_fine,
                stato__in=['APERTA', 'APPROVATA_RA', 'INVIATA', 'ACCETTATA', 'COMPLETATA']
            ).exclude(pk=richiesta.pk).select_related(
                'assegnazione_originale__cliente',
                'assegnazione_originale__turno__squadra',
                'dipendente_assente'
            )
            richieste_target.extend(list(altre))

    now = timezone.now()
    today = now.date()
    bot_token = getattr(settings, 'TELEGRAM_BOT_TOKEN', '')
    confermate_count = 0

    for req in richieste_target:
        old_sost_id = req.sostituto_id
        req.sostituto = sostituto
        req.stato = 'COMPLETATA'
        if not req.approvata_ra_il:
            req.approvata_ra_il = now
        if not req.inviata_sostituto_il:
            req.inviata_sostituto_il = now
        req.risposta_sostituto_il = now
        if not req.sostituti_candidati:
            req.sostituti_candidati = [sostituto.pk]
        elif sostituto.pk not in req.sostituti_candidati:
            req.sostituti_candidati = [sostituto.pk] + list(req.sostituti_candidati)

        assegn = req.assegnazione_originale
        cliente = assegn.cliente
        if sostituto.latitudine and sostituto.longitudine and cliente.latitudine and cliente.longitudine:
            try:
                req.distanza_km = geodesic(
                    (sostituto.latitudine, sostituto.longitudine),
                    (cliente.latitudine, cliente.longitudine)
                ).km
            except Exception:
                pass

        nota_uff = f"Confermata dall'Ufficio: {sostituto.cognome} {sostituto.nome}"
        if nota_uff not in (req.note or ''):
            req.note = f"{req.note}\n{nota_uff}".strip()
        req.save()
        confermate_count += 1

        # Rimuovi eventuale TimeTracking del dipendente assente su questo turno
        if req.dipendente_assente_id:
            TimeTracking.objects.filter(assegnazione=assegn, dipendente_id=req.dipendente_assente_id).delete()

        # Se c'era un precedente sostituto diverso non facente parte della squadra, rimuovi il suo TimeTracking
        if old_sost_id and old_sost_id != sostituto.pk:
            sq = assegn.turno.squadra if assegn.turno else None
            sq_ids = set()
            if sq:
                sq_ids.update(sq.componenti.values_list('id', flat=True))
                if sq.caposquadra_id:
                    sq_ids.add(sq.caposquadra_id)
            if old_sost_id not in sq_ids:
                TimeTracking.objects.filter(assegnazione=assegn, dipendente_id=old_sost_id).delete()

        # Per i turni già svolti o odierni (data <= today), registra e valida automaticamente
        # le ore previste del turno sul sostituto (fondamentale soprattutto per chi non ha Telegram!)
        if assegn.turno and assegn.turno.data <= today:
            ore_prev = None
            if assegn.ore_previste_contratto and float(assegn.ore_previste_contratto) > 0:
                ore_prev = Decimal(str(assegn.ore_previste_contratto))
            elif assegn.orario_inizio_previsto and assegn.orario_fine_previsto:
                t1 = assegn.orario_inizio_previsto
                t2 = assegn.orario_fine_previsto
                minuti = (t2.hour * 60 + t2.minute) - (t1.hour * 60 + t1.minute)
                if minuti < 0:
                    minuti += 24 * 60
                if minuti > 0:
                    ore_prev = Decimal(str(round(minuti / 60.0, 2)))
            if ore_prev and ore_prev > 0:
                assente_lbl = f"{req.dipendente_assente.cognome} {req.dipendente_assente.nome}" if req.dipendente_assente else "Assente"
                existing_tts = list(TimeTracking.objects.filter(dipendente=sostituto, assegnazione=assegn).order_by('id'))
                if existing_tts:
                    tt_sost = existing_tts[0]
                    if len(existing_tts) > 1:
                        TimeTracking.objects.filter(id__in=[t.id for t in existing_tts[1:]]).delete()
                    if not tt_sost.ore_dichiarate:
                        tt_sost.ore_dichiarate = ore_prev
                    tt_sost.is_validated = True
                    tt_sost.save()
                else:
                    TimeTracking.objects.create(
                        dipendente=sostituto,
                        assegnazione=assegn,
                        ore_dichiarate=ore_prev,
                        is_validated=True,
                        source='ADMIN',
                        note=f"Sostituzione di {assente_lbl} ({req.motivo_assenza})",
                    )

        # Invia promemoria su Telegram al sostituto (se ha Telegram) e notifica completamento
        if bot_token and sostituto.telegram_chat_id:
            try:
                orario_str = f"{assegn.orario_inizio_previsto.strftime('%H:%M')}-{assegn.orario_fine_previsto.strftime('%H:%M')}" if (assegn.orario_inizio_previsto and assegn.orario_fine_previsto) else "N/D"
                msg_sost = (
                    f"✅ SOSTITUZIONE CONFERMATA DALL'UFFICIO\n\n"
                    f"📍 Cliente: {cliente.ragione_sociale}\n"
                    f"📫 Indirizzo: {cliente.indirizzo_sede or 'N/D'}\n"
                    f"📅 Data: {assegn.turno.data.strftime('%d/%m/%Y')}\n"
                    f"🕐 Orario: {orario_str}\n"
                    f"👤 In sostituzione di: {req.dipendente_assente}\n\n"
                    f"L'Amministrazione ha registrato la tua assegnazione per questo turno. Buon lavoro! 👍"
                )
                requests.post(
                    f"https://api.telegram.org/bot{bot_token}/sendMessage",
                    json={"chat_id": sostituto.telegram_chat_id, "text": msg_sost},
                    timeout=5
                )
            except Exception:
                pass

        try:
            _notifica_completamento(req)
        except Exception:
            pass

    sost_nome = f"{sostituto.cognome} {sostituto.nome}"
    extra_str = f" su {confermate_count} turni dell'assenza" if confermate_count > 1 else " sul turno selezionato"
    return {
        'ok': True,
        'richiesta': richiesta,
        'sostituto_nome': sost_nome,
        'confermate_count': confermate_count,
        'turni_aggiornati': confermate_count,
        'message': f"Sostituto {sost_nome} confermato dall'Ufficio{extra_str}.",
    }


def gestisci_sostituzioni_turno_admin(assign, esclusi_ids, sostituzioni_esclusi=None):
    """
    Gestisce in modo diretto (senza necessità di validazione assenza o attesa risposta Telegram)
    la selezione/rimozione dei sostituti per i dipendenti deselezionati nella scheda del turno:
    - Aggiorna assign.dipendenti_esclusi
    - Se un dipendente viene ri-selezionato (non più in esclusi_ids e non in assenza), annulla
      l'eventuale RichiestaSostituzione da turno e rimuove il TimeTracking del vecchio sostituto.
    - Se per un dipendente deselezionato viene scelto un sostituto, crea/aggiorna la
      RichiestaSostituzione direttamente in stato COMPLETATA tramite assegna_sostituto_da_ufficio
      e allinea eventuale TimeTracking già presente sul turno.
    """
    from .models import RichiestaSostituzione, Dipendente, Assenza, TimeTracking, ResponsabileArea

    esclusi_set = set(int(x) for x in (esclusi_ids or []) if str(x).isdigit())
    assign.dipendenti_esclusi.set(list(esclusi_set))

    data_turno = assign.turno.data
    squadra = assign.turno.squadra

    assenti_ids = set(Assenza.objects.filter(
        data_inizio__lte=data_turno,
        data_fine__gte=data_turno
    ).exclude(stato_approvazione='RIFIUTATA').values_list('dipendente_id', flat=True))

    # Normalizza mappa {int(dip_escluso_id): int(sostituto_id) | None}
    sost_map = {}
    if isinstance(sostituzioni_esclusi, dict):
        for k, v in sostituzioni_esclusi.items():
            if str(k).isdigit():
                sost_map[int(k)] = int(v) if (v and str(v).isdigit() and int(v) > 0) else None

    # Componenti standard della squadra per verificare se un ex-sostituto fa già parte della squadra
    squadra_member_ids = set()
    if squadra:
        squadra_member_ids.update(squadra.componenti.values_list('id', flat=True))
        if squadra.caposquadra_id:
            squadra_member_ids.add(squadra.caposquadra_id)

    # 1. Dipendenti ri-selezionati (non più in esclusi_set e non in assenza): annulla sostituzioni da turno
    active_reqs = RichiestaSostituzione.objects.filter(
        assegnazione_originale=assign,
        stato__in=['APERTA', 'APPROVATA_RA', 'INVIATA', 'ACCETTATA', 'COMPLETATA']
    )
    for req in active_reqs:
        if req.dipendente_assente_id not in esclusi_set and req.dipendente_assente_id not in assenti_ids:
            old_sost_id = req.sostituto_id
            req.stato = 'ANNULLATA'
            req.save(update_fields=['stato'])
            if old_sost_id and (old_sost_id not in squadra_member_ids or old_sost_id in esclusi_set):
                TimeTracking.objects.filter(assegnazione=assign, dipendente_id=old_sost_id).delete()

    # 2. Rimuovi TimeTracking dei dipendenti esclusi
    if esclusi_set:
        TimeTracking.objects.filter(assegnazione=assign, dipendente_id__in=esclusi_set).delete()

    # 3. Gestisci sostituti per i dipendenti deselezionati
    ra = None
    if squadra:
        try:
            ra = ResponsabileArea.objects.filter(squadre=squadra).first()
        except Exception:
            pass

    for dip_escluso_id in list(esclusi_set):
        if dip_escluso_id not in sost_map:
            continue

        target_sost_id = sost_map[dip_escluso_id]
        req_esistente = RichiestaSostituzione.objects.filter(
            assegnazione_originale=assign,
            dipendente_assente_id=dip_escluso_id,
            stato__in=['APERTA', 'APPROVATA_RA', 'INVIATA', 'ACCETTATA', 'COMPLETATA']
        ).order_by('-id').first()

        if not target_sost_id:
            # Nessun sostituto selezionato -> se c'era una sostituzione attiva la annulliamo
            if req_esistente:
                old_sost_id = req_esistente.sostituto_id
                req_esistente.stato = 'ANNULLATA'
                req_esistente.save(update_fields=['stato'])
                if old_sost_id and (old_sost_id not in squadra_member_ids or old_sost_id in esclusi_set):
                    TimeTracking.objects.filter(assegnazione=assign, dipendente_id=old_sost_id).delete()
            continue

        sostituto = Dipendente.objects.filter(pk=target_sost_id).first()
        dip_escluso = Dipendente.objects.filter(pk=dip_escluso_id).first()
        if not sostituto or not dip_escluso:
            continue

        # Se il sostituto scelto era per caso tra gli esclusi, rimuovilo dagli esclusi
        if sostituto.pk in esclusi_set:
            esclusi_set.discard(sostituto.pk)
            assign.dipendenti_esclusi.remove(sostituto)

        if req_esistente:
            old_sost_id = req_esistente.sostituto_id
            if old_sost_id and old_sost_id != sostituto.pk:
                if old_sost_id not in squadra_member_ids or old_sost_id in esclusi_set:
                    TimeTracking.objects.filter(assegnazione=assign, dipendente_id=old_sost_id).delete()
            if req_esistente.sostituto_id != sostituto.pk or req_esistente.stato != 'COMPLETATA':
                assegna_sostituto_da_ufficio(req_esistente.pk, sostituto_id=sostituto.pk, applica_a_periodo=False)
        else:
            now = timezone.now()
            nuova_req = RichiestaSostituzione.objects.create(
                assegnazione_originale=assign,
                dipendente_assente=dip_escluso,
                motivo_assenza='SOSTITUZIONE DA TURNO',
                responsabile_area=ra,
                sostituto=sostituto,
                stato='COMPLETATA',
                approvata_ra_il=now,
                inviata_sostituto_il=now,
                risposta_sostituto_il=now,
                sostituti_candidati=[sostituto.pk],
                note=f"Sostituzione diretta da scheda turno (Amministrazione)",
            )
            assegna_sostituto_da_ufficio(nuova_req.pk, sostituto_id=sostituto.pk, applica_a_periodo=False)

        # Se sul turno sono già state registrate/validate le ore per altri componenti attivi,
        # allinea automaticamente anche il TimeTracking del sostituto!
        ref_tt = TimeTracking.objects.filter(
            assegnazione=assign
        ).exclude(
            dipendente_id__in=esclusi_set
        ).exclude(
            dipendente_id=sostituto.pk
        ).order_by('-is_validated', '-id').first()

        if ref_tt and (ref_tt.ore_dichiarate is not None or ref_tt.durata_ore):
            ore_ref = ref_tt.ore_dichiarate if ref_tt.ore_dichiarate is not None else ref_tt.durata_ore
            tt_sost, created = TimeTracking.objects.get_or_create(
                dipendente=sostituto,
                assegnazione=assign,
                defaults={
                    'ore_dichiarate': ore_ref,
                    'is_validated': ref_tt.is_validated,
                    'source': 'ADMIN',
                    'note': ref_tt.note or f"Sostituto di {dip_escluso.cognome} {dip_escluso.nome}",
                }
            )
            if not created:
                tt_sost.ore_dichiarate = ore_ref
                tt_sost.is_validated = ref_tt.is_validated
                tt_sost.save()



def avvalla_assenza_da_amministrazione(assenza_id, note_admin=''):
    """
    Procedura di avvallo dell'amministrazione:
    1. Imposta lo stato a APPROVATA
    2. Avvia la procedura di sostituzione creando le RichiestaSostituzione per i turni scoperti
    3. Notifica il dipendente via Telegram
    """
    from .models import Assenza
    import requests
    from django.conf import settings

    try:
        assenza = Assenza.objects.get(pk=assenza_id)
    except Assenza.DoesNotExist:
        return {'ok': False, 'error': 'Assenza non trovata'}

    assenza.stato_approvazione = 'APPROVATA'
    assenza.is_processed = True
    assenza.approvata_da_admin_il = timezone.now()
    if note_admin:
        assenza.note = f"{assenza.note}\nNote Admin: {note_admin}".strip()
    assenza.save()

    avvia_sostituzione_per_assenza(assenza)
    richieste_attive = get_richieste_sostituzione_per_assenza(assenza)
    num_sostituzioni = len(richieste_attive)
    richieste_ids = [r.id for r in richieste_attive]

    # Notifica Telegram al Dipendente
    dip = assenza.dipendente
    if dip.telegram_chat_id:
        bot_token = getattr(settings, 'TELEGRAM_BOT_TOKEN', '')
        if bot_token:
            if assenza.data_inizio == assenza.data_fine:
                periodo_str = assenza.data_inizio.strftime('%d/%m/%Y')
            else:
                periodo_str = f"{assenza.data_inizio.strftime('%d/%m/%Y')} - {assenza.data_fine.strftime('%d/%m/%Y')}"

            orario_str = f" ({assenza.get_orario_display()})" if assenza.ora_inizio else ""

            msg_dip = (
                f"✅ AVVALLO AMMINISTRAZIONE\n\n"
                f"La tua comunicazione di {assenza.tipo} per il periodo {periodo_str}{orario_str} "
                f"è stata AVVALATA E APPROVATA dall'Amministrazione.\n\n"
            )
            if num_sostituzioni > 0:
                msg_dip += f"🔄 In gestione la sostituzione per {num_sostituzioni} turno/i nel periodo."
            else:
                msg_dip += f"ℹ️ Nessun turno da sostituire nel periodo."

            try:
                requests.post(
                    f"https://api.telegram.org/bot{bot_token}/sendMessage",
                    json={'chat_id': dip.telegram_chat_id, 'text': msg_dip},
                    timeout=5
                )
            except Exception:
                pass

    return {
        'ok': True,
        'assenza': assenza,
        'num_sostituzioni': num_sostituzioni,
        'richieste_ids': richieste_ids,
        'prima_richiesta_id': richieste_ids[0] if richieste_ids else None,
    }


def rifiuta_assenza_da_amministrazione(assenza_id, note_admin=''):
    """
    Rifiuta l'assenza da parte dell'amministrazione.
    """
    from .models import Assenza
    import requests
    from django.conf import settings

    try:
        assenza = Assenza.objects.get(pk=assenza_id)
    except Assenza.DoesNotExist:
        return {'ok': False, 'error': 'Assenza non trovata'}

    assenza.stato_approvazione = 'RIFIUTATA'
    if note_admin:
        assenza.note = f"{assenza.note}\nNote Admin Rifiuto: {note_admin}".strip()
    assenza.save()

    # Notifica Telegram al Dipendente
    dip = assenza.dipendente
    if dip.telegram_chat_id:
        bot_token = getattr(settings, 'TELEGRAM_BOT_TOKEN', '')
        if bot_token:
            if assenza.data_inizio == assenza.data_fine:
                periodo_str = assenza.data_inizio.strftime('%d/%m/%Y')
            else:
                periodo_str = f"{assenza.data_inizio.strftime('%d/%m/%Y')} - {assenza.data_fine.strftime('%d/%m/%Y')}"

            msg_dip = (
                f"❌ COMUNICAZIONE NON AVVALATA\n\n"
                f"La tua comunicazione di {assenza.tipo} per il periodo {periodo_str} "
                f"NON è stata avvallata dall'Amministrazione.\n\n"
                f"Ti invitiamo a contattare la gestione per chiarimenti."
            )
            try:
                requests.post(
                    f"https://api.telegram.org/bot{bot_token}/sendMessage",
                    json={'chat_id': dip.telegram_chat_id, 'text': msg_dip},
                    timeout=5
                )
            except Exception:
                pass

    return {'ok': True, 'assenza': assenza}


# ==============================================================================
# GESTIONE AVVALLO PASSAGGI PROCEDURE & OPERATORE ATTIVO PORTALE
# ==============================================================================

def get_operatore_portale(request):
    """
    Determina il Dipendente / Responsabile attualmente autenticato sul Portale
    ESCLUSIVAMENTE in base alle credenziali personali di accesso (senza selettore / tendina operatore):
    1. Da utente Django loggato (Titolare collegato, email, nome+cognome, username)
    2. Da sessione WebApp personale 'dipendente_app_id' (autenticata con CF + PIN)
    """
    from .models import Dipendente, Titolare
    from django.db.models import Q

    if not request:
        return None

    # Rimuovi eventuale vecchia chiave di cambio operatore manuale in sessione
    try:
        if hasattr(request, 'session') and 'operatore_portale_id' in request.session:
            request.session.pop('operatore_portale_id', None)
    except Exception:
        pass

    user = getattr(request, 'user', None)
    if user and getattr(user, 'is_authenticated', False):
        try:
            from .accessi_service import get_profilo_accesso_corrente
            prof_acc, _, _ = get_profilo_accesso_corrente(request)
            if prof_acc and prof_acc.dipendente:
                return prof_acc.dipendente
        except Exception:
            pass

        uname = (user.username or '').strip().lower()
        if uname == 'admin':
            dip_serra = Dipendente.objects.filter(nome__iexact='GIAN CARLO', cognome__iexact='SERRA').first()
            if dip_serra:
                return dip_serra

        try:
            tit = Titolare.objects.filter(user=user).select_related('dipendente').first()
            if tit and tit.dipendente:
                return tit.dipendente
        except Exception:
            pass

        if user.first_name and user.last_name:
            dip = Dipendente.objects.filter(
                nome__iexact=user.first_name.strip(),
                cognome__iexact=user.last_name.strip(),
            ).first()
            if dip:
                return dip

        if user.email:
            dip = Dipendente.objects.filter(email__iexact=user.email.strip()).first()
            if dip:
                return dip

        if uname and uname != 'admin':
            dip = Dipendente.objects.filter(
                Q(nome__iexact=uname) | Q(cognome__iexact=uname)
            ).first()
            if dip:
                return dip

    try:
        webapp_id = request.session.get('dipendente_app_id')
        if webapp_id and str(webapp_id).isdigit():
            dip = Dipendente.objects.filter(pk=int(webapp_id)).first()
            if dip:
                return dip
    except Exception:
        pass

    return None


def get_operatori_rapidi_portale():
    """
    Restituisce i colleghi principali (Responsabili, Titolari, Ufficio: es. Simone, Roberta, Giorgio, Sonia, Gian Carlo)
    per i pulsanti rapidi di selezione operatore e di richiesta avvallo.
    """
    from .models import Dipendente, ResponsabileArea, Titolare, ProceduraAvviata, AvvalloPassoProcedura
    from django.db.models import Q

    try:
        ra_ids = set(ResponsabileArea.objects.values_list('dipendente_id', flat=True))
        tit_ids = set(Titolare.objects.exclude(dipendente_id__isnull=True).values_list('dipendente_id', flat=True))
        proc_ids = set(ProceduraAvviata.objects.exclude(dipendente_id__isnull=True).values_list('dipendente_id', flat=True))
        avv_ids = set(AvvalloPassoProcedura.objects.values_list('dipendente_id', flat=True))

        key_dips = list(
            Dipendente.objects.filter(
                Q(riceve_notifiche_messaggi=True)
                | Q(id__in=(ra_ids | tit_ids | proc_ids | avv_ids))
                | Q(nome__iexact='SIMONE', cognome__iexact='CORTINOVIS')
                | Q(nome__iexact='ROBERTA', cognome__iexact='GAMBA')
                | Q(nome__iexact='GIORGIO', cognome__iexact='GAMBA')
                | Q(nome__iexact='SONIA', cognome__iexact='CAVALERA')
                | Q(nome__iexact='GIAN CARLO', cognome__iexact='SERRA')
                | Q(nome__iexact='CONSUELO', cognome__iexact='PINA')
            ).exclude(
                nome__iexact='GIORGIO', cognome__iexact='BORRINI'
            ).exclude(stato='INATTIVO').distinct()
        )

        # Ordina mettendo prima Simone, Roberta, Giorgio, Sonia, Gian Carlo
        priority_order = ['SIMONE', 'ROBERTA', 'GIORGIO', 'SONIA', 'GIAN CARLO', 'CONSUELO']
        def _sort_key(d):
            n_up = (d.nome or '').strip().upper()
            idx = priority_order.index(n_up) if n_up in priority_order else 99
            return (idx, d.cognome or '', d.nome or '')

        key_dips.sort(key=_sort_key)
        return key_dips
    except Exception:
        return []


def passo_bloccato_da_avvallo_precedente(passo):
    """
    Verifica se nella stessa ProceduraAvviata esiste un passaggio precedente (ordine < passo.ordine)
    che richiede l'avvallo bloccante e non ha ancora ricevuto tutti gli OK (o non è completato).
    Restituisce (passo_bloccante, lista_nomi_in_attesa) oppure (None, []).
    """
    if not passo or not passo.procedura_id:
        return None, []

    passi_prec = (
        passo.procedura.passaggi.filter(ordine__lt=passo.ordine)
        .prefetch_related('avvalli__dipendente')
        .order_by('ordine', 'id')
    )
    for pp in passi_prec:
        avvalli_pp = list(pp.avvalli.all())
        if avvalli_pp and pp.bloccante:
            in_attesa = [a for a in avvalli_pp if a.stato != 'APPROVATO']
            if in_attesa or not pp.completato:
                nomi = [f"{a.dipendente.nome} {a.dipendente.cognome}" for a in (in_attesa or avvalli_pp)]
                return pp, nomi
    return None, []


def richiedi_avvallo_passo_procedura(
    passo,
    dipendenti_ids,
    richiesto_da=None,
    nota_richiesta='',
    bloccante=True,
    reinvia_notifica=False,
):
    """
    Imposta i colleghi incaricati dell'avvallo di uno specifico passaggio di una procedura avviata
    e invia loro automaticamente una notifica via Telegram (con pulsante inline 'Do l'OK')
    oltre a metterla in evidenza nella Dashboard del portale.
    """
    from .models import Dipendente, AvvalloPassoProcedura, MessaggioChat
    from .utils_kandor_chat import send_telegram_message

    pratica = passo.procedura
    responsabile = richiesto_da or pratica.dipendente
    nota_clean = (nota_richiesta or '').strip()

    clean_ids = []
    for raw_id in (dipendenti_ids or []):
        try:
            val = int(raw_id)
            if val not in clean_ids:
                clean_ids.append(val)
        except (ValueError, TypeError):
            pass

    if not clean_ids:
        passo.avvalli.all().delete()
        passo.richiede_avvallo = False
        passo.save(update_fields=['richiede_avvallo'])
        pratica.ricalcola_stato()
        return {
            'ok': True,
            'notificati_telegram': 0,
            'totale_incaricati': 0,
            'nomi_incaricati': [],
            'message': f'Richiesta di avvallo rimossa dal punto #{passo.ordine}.',
        }

    # Rimuovi eventuali incaricati non più presenti nella selezione
    passo.avvalli.exclude(dipendente_id__in=clean_ids).delete()

    dips_map = {d.id: d for d in Dipendente.objects.filter(pk__in=clean_ids)}
    dips_ordered = [dips_map[did] for did in clean_ids if did in dips_map]

    notificati_tg = 0
    nomi_incaricati = []

    resp_nome = f"{responsabile.nome} {responsabile.cognome}" if responsabile else "Amministrazione"
    cliente_str = f"\n🏢 *Cliente:* {pratica.cliente.ragione_sociale}" if pratica.cliente else ""
    modello_str = f" ({pratica.modello.nome})" if pratica.modello else ""
    nota_str = (
        f"\n💬 *Dettaglio richiesta:* {nota_clean}"
        if nota_clean
        else (f"\n📝 *Istruzioni:* {passo.descrizione}" if passo.descrizione else "")
    )

    for dip in dips_ordered:
        nomi_incaricati.append(f"{dip.nome} {dip.cognome}")
        avv, created = AvvalloPassoProcedura.objects.get_or_create(
            passo=passo,
            dipendente=dip,
            defaults={
                'richiesto_da': responsabile,
                'stato': 'IN_ATTESA',
                'nota_richiesta': nota_clean,
                'letto_da_responsabile': False,
            }
        )
        if not created:
            if responsabile and avv.richiesto_da_id != responsabile.id:
                avv.richiesto_da = responsabile
            if nota_clean or 'nota_richiesta' in locals():
                avv.nota_richiesta = nota_clean
            if reinvia_notifica and avv.stato != 'APPROVATO':
                avv.stato = 'IN_ATTESA'
            avv.save()

        deve_notificare = (created or reinvia_notifica or not avv.notifica_telegram_inviata) and avv.stato != 'APPROVATO'
        if deve_notificare:
            testo_tg = (
                f"🔔 *RICHIESTA DI AVVALLO / INCARICO PROCEDURA*\n\n"
                f"Ciao *{dip.nome}*, ti è stato richiesto di verificare e dare l'OK a un passaggio operativo:\n\n"
                f"📋 *Procedura:* {pratica.titolo}{modello_str}"
                f"{cliente_str}\n"
                f"👤 *Responsabile procedura:* {resp_nome}\n"
                f"🔢 *Passaggio #{passo.ordine}:* {passo.titolo}"
                f"{nota_str}\n\n"
                f"👇 *Premi il pulsante qui sotto per dare subito l'OK (oppure apri la Dashboard del Portale):*"
            )
            keyboard = {
                'inline_keyboard': [
                    [
                        {
                            'text': f"✅ Do l'OK — Avvalla Punto #{passo.ordine}",
                            'callback_data': f"avvalla_passo_{avv.id}",
                        }
                    ],
                    [
                        {
                            'text': '🌐 Apri sul Portale Kandor',
                            'url': f"https://kandor.187.126.30.207.sslip.io/procedure/?pratica={pratica.id}",
                        }
                    ],
                ]
            }
            sent_ok = False
            if dip.telegram_chat_id:
                sent_ok = send_telegram_message(dip.telegram_chat_id, testo_tg, reply_markup=keyboard)
                if sent_ok:
                    notificati_tg += 1
                    avv.notifica_telegram_inviata = True
                    avv.save(update_fields=['notifica_telegram_inviata'])
            try:
                MessaggioChat.objects.create(
                    dipendente=dip,
                    testo=testo_tg,
                    direzione='OUT',
                )
            except Exception:
                pass

    passo.richiede_avvallo = True
    passo.bloccante = bool(bloccante)
    # Se c'è almeno un avvallo non ancora APPROVATO, il flag del passaggio resta in attesa
    if passo.avvalli.exclude(stato='APPROVATO').exists():
        passo.completato = False
        passo.data_completamento = None
    passo.save(update_fields=['richiede_avvallo', 'bloccante', 'completato', 'data_completamento'])
    pratica.ricalcola_stato()

    nomi_str = ", ".join(nomi_incaricati)
    tg_info = f" (notifica Telegram inviata a {notificati_tg} colleghi + messa in evidenza in Dashboard)" if notificati_tg else " (messa in evidenza sulla Dashboard del portale)"
    return {
        'ok': True,
        'notificati_telegram': notificati_tg,
        'totale_incaricati': len(nomi_incaricati),
        'nomi_incaricati': nomi_incaricati,
        'message': f"Richiesta di avvallo per il punto #{passo.ordine} inviata a: {nomi_str}{tg_info}.",
    }


def conferma_avvallo_passo_procedura(
    avvallo_id=None,
    passo_id=None,
    dipendente_id=None,
    nota_risposta='',
    source='PORTALE',
):
    """
    Registra l'OK (avvallo) di un collega su un passaggio di una procedura avviata.
    Quando tutti i colleghi selezionati su quel passaggio hanno dato l'OK:
    - Il flag del passaggio si spunta automaticamente (completato = True)
    - I passaggi successivi vengono sbloccati
    - Il Responsabile della procedura (es. Simone) riceve una notifica su Telegram e in Dashboard.
    """
    from .models import AvvalloPassoProcedura, MessaggioChat
    from .utils_kandor_chat import send_telegram_message

    avvallo = None
    if avvallo_id:
        avvallo = (
            AvvalloPassoProcedura.objects.select_related(
                'passo__procedura__dipendente',
                'passo__procedura__cliente',
                'passo__procedura__modello',
                'dipendente',
                'richiesto_da',
            )
            .filter(pk=avvallo_id)
            .first()
        )
    elif passo_id and dipendente_id:
        avvallo = (
            AvvalloPassoProcedura.objects.select_related(
                'passo__procedura__dipendente',
                'passo__procedura__cliente',
                'passo__procedura__modello',
                'dipendente',
                'richiesto_da',
            )
            .filter(passo_id=passo_id, dipendente_id=dipendente_id)
            .first()
        )
    elif passo_id:
        avvallo = (
            AvvalloPassoProcedura.objects.select_related(
                'passo__procedura__dipendente',
                'passo__procedura__cliente',
                'passo__procedura__modello',
                'dipendente',
                'richiesto_da',
            )
            .filter(passo_id=passo_id, stato='IN_ATTESA')
            .first()
        )

    if not avvallo:
        return {'ok': False, 'error': 'Richiesta di avvallo non trovata.'}

    now = timezone.now()
    avvallo.stato = 'APPROVATO'
    avvallo.data_risposta = now
    avvallo.letto_da_responsabile = False
    if nota_risposta:
        avvallo.nota_risposta = (nota_risposta or '').strip()
    avvallo.save()

    passo = avvallo.passo
    pratica = passo.procedura
    responsabile = pratica.dipendente or avvallo.richiesto_da

    tutti_avvalli = list(passo.avvalli.select_related('dipendente').all())
    in_attesa = [a for a in tutti_avvalli if a.stato != 'APPROVATO']
    approvati = [a for a in tutti_avvalli if a.stato == 'APPROVATO']

    collega_nome = f"{avvallo.dipendente.nome} {avvallo.dipendente.cognome}"
    tutti_ok = (len(in_attesa) == 0)

    if tutti_ok:
        nomi_ok = ", ".join(f"{a.dipendente.nome} {a.dipendente.cognome}" for a in approvati)
        passo.completato = True
        passo.data_completamento = now
        nota_avv = f"Avvallato da: {nomi_ok}"
        if avvallo.nota_risposta:
            nota_avv += f" ({avvallo.nota_risposta})"
        if not passo.note_esecuzione:
            passo.note_esecuzione = nota_avv
        elif nota_avv not in passo.note_esecuzione:
            passo.note_esecuzione = f"{passo.note_esecuzione} | {nota_avv}"[:500]
        passo.save()
        pratica.ricalcola_stato()

        if responsabile:
            testo_resp = (
                f"✅ *AVVALLO COMPLETATO — PUOI CONTINUARE LA PROCEDURA!*\n\n"
                f"📋 *Procedura:* {pratica.titolo}\n"
                f"🔢 *Passaggio #{passo.ordine} completato:* {passo.titolo}\n"
                f"👥 *OK ricevuto da:* {nomi_ok}\n\n"
                f"Il flag del passaggio #{passo.ordine} è stato attivato automaticamente ✅.\n"
                f"Ora puoi proseguire la procedura seguendo gli altri punti!"
            )
            keyboard_resp = {
                'inline_keyboard': [
                    [
                        {
                            'text': '🚀 Continua Procedura sul Portale',
                            'url': f"https://kandor.187.126.30.207.sslip.io/procedure/?pratica={pratica.id}",
                        }
                    ]
                ]
            }
            if responsabile.telegram_chat_id:
                send_telegram_message(responsabile.telegram_chat_id, testo_resp, reply_markup=keyboard_resp)
            try:
                MessaggioChat.objects.create(
                    dipendente=responsabile,
                    testo=testo_resp,
                    direzione='OUT',
                )
            except Exception:
                pass

        return {
            'ok': True,
            'tutti_approvati': True,
            'passo': passo,
            'pratica': pratica,
            'avvallo': avvallo,
            'message': f"✅ OK registrato da {collega_nome}! Tutti gli avvalli per il punto #{passo.ordine} sono completati: il passaggio è stato spuntato e {responsabile.nome if responsabile else 'il responsabile'} è stato notificato.",
        }
    else:
        nomi_mancanti = ", ".join(f"{a.dipendente.nome} {a.dipendente.cognome}" for a in in_attesa)
        if responsabile and responsabile.telegram_chat_id:
            testo_parz = (
                f"👍 *AGGIORNAMENTO AVVALLO PROCEDURA*\n\n"
                f"📋 *Procedura:* {pratica.titolo}\n"
                f"🔢 *Passaggio #{passo.ordine}:* {passo.titolo}\n"
                f"✅ *{collega_nome}* ha dato l'OK!\n"
                f"⏳ *In attesa di:* {nomi_mancanti}"
            )
            send_telegram_message(responsabile.telegram_chat_id, testo_parz)

        return {
            'ok': True,
            'tutti_approvati': False,
            'passo': passo,
            'pratica': pratica,
            'avvallo': avvallo,
            'nomi_mancanti': nomi_mancanti,
            'message': f"👍 OK registrato da {collega_nome}! In attesa dell'OK di: {nomi_mancanti}.",
        }


def get_dipendenti_con_turni_futuri_ids(data_riferimento=None):
    """
    Restituisce l'insieme (set) degli ID dei dipendenti effettivamente utilizzati/assegnati
    in almeno un turno di lavoro a partire da 'data_riferimento' (default: data odierna) in avanti.
    Tiene conto di:
    1. Capisquadra di turni futuri non escluse e non sospese.
    2. Componenti di squadra di turni futuri non escluse e non sospese.
    3. Sostituti con RichiestaSostituzione ACCETTATA o COMPLETATA su turni futuri.
    """
    if data_riferimento is None:
        data_riferimento = timezone.now().date()

    from django.db import models
    from .models import AssegnazioneTurno, RichiestaSostituzione

    qs_future = AssegnazioneTurno.objects.filter(
        turno__data__gte=data_riferimento,
        is_sospeso=False
    )

    capo_ids = set(
        qs_future.filter(turno__squadra__caposquadra__isnull=False)
        .exclude(dipendenti_esclusi=models.F('turno__squadra__caposquadra'))
        .values_list('turno__squadra__caposquadra_id', flat=True)
        .distinct()
    )

    comp_ids = set(
        qs_future.filter(turno__squadra__componenti__isnull=False)
        .exclude(dipendenti_esclusi=models.F('turno__squadra__componenti'))
        .values_list('turno__squadra__componenti__id', flat=True)
        .distinct()
    )

    sost_ids = set(
        RichiestaSostituzione.objects.filter(
            assegnazione_originale__turno__data__gte=data_riferimento,
            stato__in=['ACCETTATA', 'COMPLETATA'],
            sostituto__isnull=False
        )
        .values_list('sostituto_id', flat=True)
        .distinct()
    )

    return capo_ids | comp_ids | sost_ids


# ==============================================================================
# AVVALLO ORE EXTRA (Report Paghe / Modifica Ore Giornaliere)
# ==============================================================================

def _escape_tg_md(text):
    """Esegue l'escape dei caratteri speciali Markdown Telegram v1."""
    if not text:
        return ''
    s = str(text)
    for ch in ('\\', '*', '_', '`', '['):
        s = s.replace(ch, f'\\{ch}')
    return s


def get_responsabili_avvallo_ore_extra():
    """
    Restituisce i responsabili selezionabili dalla tendina di avvallo ore extra.
    Parte da get_operatori_rapidi_portale() e integra eventuali Dipendenti attivi
    collegati a un ProfiloAccessoPortale attivo, mantenendo l'ordine di priorità
    (Simone Cortinovis in cima).
    """
    from .models import Dipendente, ProfiloAccessoPortale

    base_dips = list(get_operatori_rapidi_portale())
    seen_ids = {d.id for d in base_dips}

    try:
        prof_dip_ids = list(
            ProfiloAccessoPortale.objects.filter(
                attivo=True,
                dipendente__isnull=False,
            ).values_list('dipendente_id', flat=True)
        )
        extra_ids = [did for did in prof_dip_ids if did and did not in seen_ids]
        if extra_ids:
            extra_dips = list(
                Dipendente.objects.filter(pk__in=extra_ids)
                .exclude(stato='INATTIVO')
                .exclude(nome__iexact='GIORGIO', cognome__iexact='BORRINI')
            )
            base_dips.extend(extra_dips)
    except Exception:
        pass

    priority_order = ['SIMONE', 'ROBERTA', 'GIORGIO', 'SONIA', 'GIAN CARLO', 'CONSUELO']

    def _sort_key(d):
        n_up = (d.nome or '').strip().upper()
        idx = priority_order.index(n_up) if n_up in priority_order else 99
        return (idx, d.cognome or '', d.nome or '')

    base_dips.sort(key=_sort_key)
    return base_dips


def crea_timetracking_da_ore_extra(
    dipendente,
    cliente,
    data_giorno,
    ore_dec,
    note='',
    is_validated=True,
    source='ADMIN',
):
    """
    Crea Turno (senza usare get_or_create per evitare MultipleObjectsReturned),
    AssegnazioneTurno e TimeTracking per ore extra inserite dal pannello Paghe
    o approvate tramite richiesta di avvallo.
    """
    from datetime import time as dt_time
    from .models import Cliente as ClienteModel, TimeTracking, Turno, AssegnazioneTurno

    if not cliente:
        last_tt = (
            TimeTracking.objects.filter(
                dipendente=dipendente,
                assegnazione__cliente__isnull=False,
            )
            .order_by('-id')
            .first()
        )
        if last_tt and last_tt.assegnazione and last_tt.assegnazione.cliente:
            cliente = last_tt.assegnazione.cliente
        else:
            cliente = ClienteModel.objects.all().order_by('ragione_sociale').first()

    if not cliente:
        raise ValueError("Nessun cliente/cantiere disponibile.")

    squadra = dipendente.squadre_appartenenza.first() or dipendente.squadre_capitanate.first()
    turno = Turno.objects.filter(data=data_giorno, squadra=squadra).order_by('id').first()
    if not turno:
        turno = Turno.objects.create(data=data_giorno, squadra=squadra)

    assign = AssegnazioneTurno.objects.filter(turno=turno, cliente=cliente).order_by('id').first()
    if not assign:
        assign = AssegnazioneTurno.objects.create(
            turno=turno,
            cliente=cliente,
            orario_inizio_previsto=dt_time(8, 0),
            orario_fine_previsto=dt_time(17, 0),
            mansione_svolta="Turno inserito da Amministrazione (Report Cedolini Paghe)",
        )

    nota_finale = (note or '').strip() or "Ore inserite da calendario cedolini"
    return TimeTracking.objects.create(
        dipendente=dipendente,
        assegnazione=assign,
        ore_dichiarate=ore_dec,
        is_validated=bool(is_validated),
        note=nota_finale,
        source=source,
    )


def build_keyboard_avvallo_ore_extra(richiesta):
    """Costruisce la tastiera inline Telegram per Avvallo / Rifiuto / Modifica Ore Extra."""
    import calendar
    from django.conf import settings
    from .utils_ore import format_ore_hhmm

    base_url = getattr(settings, 'PUBLIC_BASE_URL', 'https://kandor.187.126.30.207.sslip.io').rstrip('/')
    primo_mese = richiesta.data.replace(day=1).isoformat()
    ultimo_day = calendar.monthrange(richiesta.data.year, richiesta.data.month)[1]
    ultimo_mese = richiesta.data.replace(day=ultimo_day).isoformat()
    ore_hhmm = format_ore_hhmm(richiesta.ore_richieste)

    return {
        'inline_keyboard': [
            [
                {
                    'text': f"✅ Avvalla ({ore_hhmm})",
                    'callback_data': f"avvalla_ore_extra_{richiesta.id}",
                },
                {
                    'text': "❌ Rifiuta",
                    'callback_data': f"rifiuta_ore_extra_{richiesta.id}",
                },
            ],
            [
                {
                    'text': "✏️ Modifica Ore",
                    'callback_data': f"modifica_ore_extra_{richiesta.id}",
                }
            ],
            [
                {
                    'text': "🌐 Apri Report Paghe",
                    'url': f"{base_url}/report-paghe/?data_inizio={primo_mese}&data_fine={ultimo_mese}&dipendente_id={richiesta.dipendente_id}",
                }
            ],
        ]
    }


def invia_notifica_telegram_avvallo_ore_extra(richiesta):
    """
    Invia la notifica Telegram interattiva al Responsabile designato con i tasti
    Avvalla / Rifiuta / Modifica e registra il messaggio in MessaggioChat.
    """
    from .models import MessaggioChat
    from .utils_kandor_chat import send_telegram_message
    from .utils_ore import format_ore_hhmm

    resp = richiesta.responsabile
    dip = richiesta.dipendente
    cli = richiesta.cliente
    giorni_nomi = ['Lunedì', 'Martedì', 'Mercoledì', 'Giovedì', 'Venerdì', 'Sabato', 'Domenica']
    giorno_sett = giorni_nomi[richiesta.data.weekday()]
    data_fmt = f"{giorno_sett} {richiesta.data.strftime('%d/%m/%Y')}"

    ore_hhmm = format_ore_hhmm(richiesta.ore_richieste)
    ore_dec_str = f"{float(richiesta.ore_richieste):.2f}".rstrip('0').rstrip('.')
    if '.' not in ore_dec_str:
        ore_dec_str = f"{float(richiesta.ore_richieste):.2f}"

    richiedente = richiesta.richiesto_da_nome or (
        f"{richiesta.richiesto_da.nome} {richiesta.richiesto_da.cognome}"
        if richiesta.richiesto_da
        else "Amministrazione"
    )
    nota_txt = (richiesta.note or '').strip() or "Nessuna motivazione specificata"

    testo_tg = (
        f"🕒 *RICHIESTA AVVALLO ORE EXTRA*\n\n"
        f"Ciao *{_escape_tg_md(resp.nome)}*, ti è stato richiesto l'avvallo per inserire ore extra:\n\n"
        f"👷 *Dipendente:* {_escape_tg_md(dip.cognome)} {_escape_tg_md(dip.nome)}\n"
        f"📅 *Data:* {data_fmt}\n"
        f"🏢 *Cantiere / Cliente:* {_escape_tg_md(cli.ragione_sociale)}\n"
        f"⏱️ *Ore richieste:* *{ore_hhmm}* ({ore_dec_str}h)\n"
        f"📝 *Motivazione:* {_escape_tg_md(nota_txt)}\n"
        f"👤 *Richiesta da:* {_escape_tg_md(richiedente)}\n\n"
        f"⚠️ _Le ore verranno registrate in paghe solo dopo il tuo avvallo._\n"
        f"👇 *Scegli un'azione:*"
    )
    keyboard = build_keyboard_avvallo_ore_extra(richiesta)

    sent_ok = False
    if resp.telegram_chat_id:
        sent_ok = bool(send_telegram_message(resp.telegram_chat_id, testo_tg, reply_markup=keyboard))
        if sent_ok and not richiesta.notifica_telegram_inviata:
            richiesta.notifica_telegram_inviata = True
            richiesta.save(update_fields=['notifica_telegram_inviata'])

    try:
        MessaggioChat.objects.create(
            dipendente=resp,
            testo=testo_tg,
            direzione='OUT',
        )
    except Exception:
        pass

    return sent_ok


def crea_richiesta_avvallo_ore_extra(
    dipendente,
    cliente,
    data_giorno,
    ore_dec,
    responsabile,
    note='',
    richiesto_da=None,
    richiesto_da_nome='',
    convalida_subito=True,
):
    """
    Crea una RichiestaAvvalloOreExtra in stato IN_ATTESA (senza creare TimeTracking)
    e invia subito la notifica Telegram al responsabile selezionato.
    """
    from .models import RichiestaAvvalloOreExtra
    from .utils_ore import format_ore_hhmm

    req = RichiestaAvvalloOreExtra.objects.create(
        dipendente=dipendente,
        cliente=cliente,
        data=data_giorno,
        ore_richieste=ore_dec,
        note=(note or '').strip(),
        convalida_subito=bool(convalida_subito),
        responsabile=responsabile,
        richiesto_da=richiesto_da,
        richiesto_da_nome=(richiesto_da_nome or '').strip(),
        stato='IN_ATTESA',
    )

    sent_ok = invia_notifica_telegram_avvallo_ore_extra(req)
    ore_hhmm = format_ore_hhmm(ore_dec)
    resp_nome = f"{responsabile.nome} {responsabile.cognome}"
    if sent_ok:
        msg = (
            f"Richiesta di avvallo per {ore_hhmm} ({dipendente.cognome} {dipendente.nome} - "
            f"{data_giorno.strftime('%d/%m/%Y')}) inviata via Telegram a {resp_nome}."
        )
    else:
        msg = (
            f"Richiesta di avvallo per {ore_hhmm} registrata per {resp_nome} "
            f"(Telegram non configurato sul profilo del responsabile; visibile in Dashboard Portale)."
        )

    return {
        'ok': True,
        'richiesta': req,
        'notifica_telegram_inviata': sent_ok,
        'message': msg,
    }


def _notifica_esito_avvallo_ore_extra_al_richiedente(richiesta, esito_label):
    """Notifica via Telegram chi ha inviato la richiesta (se diverso dal responsabile)."""
    from .models import MessaggioChat
    from .utils_kandor_chat import send_telegram_message
    from .utils_ore import format_ore_hhmm

    richiedente = richiesta.richiesto_da
    if not richiedente or richiedente.id == richiesta.responsabile_id:
        return False

    resp_nome = f"{richiesta.responsabile.nome} {richiesta.responsabile.cognome}"
    dip_nome = f"{richiesta.dipendente.cognome} {richiesta.dipendente.nome}"
    data_fmt = richiesta.data.strftime('%d/%m/%Y')
    ore_fin = richiesta.ore_approvate if richiesta.ore_approvate is not None else richiesta.ore_richieste
    ore_str = format_ore_hhmm(ore_fin)
    nota_r = (richiesta.nota_responsabile or '').strip()
    nota_line = f"\n💬 *Nota responsabile:* {_escape_tg_md(nota_r)}" if nota_r else ""

    if richiesta.stato == 'RIFIUTATA':
        dettaglio_ore = f"⏱️ *Ore richieste:* {format_ore_hhmm(richiesta.ore_richieste)} (NON registrate)"
    elif richiesta.stato == 'MODIFICATA_E_APPROVATA':
        dettaglio_ore = (
            f"⏱️ *Ore registrate:* *{ore_str}* "
            f"(modificate da {format_ore_hhmm(richiesta.ore_richieste)})"
        )
    else:
        dettaglio_ore = f"⏱️ *Ore registrate:* *{ore_str}*"

    testo = (
        f"{esito_label}\n\n"
        f"👷 *Dipendente:* {_escape_tg_md(dip_nome)}\n"
        f"📅 *Data:* {data_fmt}\n"
        f"🏢 *Cantiere:* {_escape_tg_md(richiesta.cliente.ragione_sociale)}\n"
        f"{dettaglio_ore}\n"
        f"👔 *Responsabile:* {_escape_tg_md(resp_nome)}"
        f"{nota_line}"
    )

    sent = False
    if richiedente.telegram_chat_id:
        sent = bool(send_telegram_message(richiedente.telegram_chat_id, testo))
    try:
        MessaggioChat.objects.create(dipendente=richiedente, testo=testo, direzione='OUT')
    except Exception:
        pass
    return sent


def approva_richiesta_avvallo_ore_extra(
    richiesta_id,
    ore_modificate=None,
    nota_responsabile='',
    source='PORTALE',
    attore=None,
):
    """
    Approva (o modifica e approva) una RichiestaAvvalloOreExtra in modo atomico e idempotente,
    creando il TimeTracking corrispondente.
    """
    from decimal import Decimal
    from django.db import transaction
    from .models import RichiestaAvvalloOreExtra
    from .utils_ore import parse_ore_input, format_ore_hhmm

    nota_resp_clean = (nota_responsabile or '').strip()

    with transaction.atomic():
        req = (
            RichiestaAvvalloOreExtra.objects.select_for_update()
            .select_related('dipendente', 'cliente', 'responsabile', 'richiesto_da')
            .filter(pk=int(richiesta_id))
            .first()
        )
        if not req:
            return {'ok': False, 'error': 'Richiesta di avvallo non trovata.'}

        if req.stato != 'IN_ATTESA':
            return {
                'ok': False,
                'already_processed': True,
                'richiesta': req,
                'error': f"Questa richiesta risulta già gestita ({req.get_stato_display()}).",
            }

        if ore_modificate is not None and str(ore_modificate).strip() != '':
            try:
                ore_finali = parse_ore_input(ore_modificate)
            except ValueError:
                return {'ok': False, 'error': 'Formato ore non valido. Usa es. 1:30 oppure 1.5.'}
            if ore_finali is None or ore_finali <= Decimal('0') or ore_finali > Decimal('24'):
                return {'ok': False, 'error': 'Le ore approvate devono essere maggiori di 0 e non superiori a 24.'}
        else:
            ore_finali = req.ore_richieste

        is_modified = (ore_finali != req.ore_richieste)
        resp_attore = attore or req.responsabile
        resp_nome = f"{resp_attore.nome} {resp_attore.cognome}" if resp_attore else "Responsabile"

        ore_orig_hhmm = format_ore_hhmm(req.ore_richieste)
        ore_fin_hhmm = format_ore_hhmm(ore_finali)

        if is_modified:
            tag_avv = f"[Modificato da {ore_orig_hhmm} a {ore_fin_hhmm} e avvallato da {resp_nome}]"
        else:
            tag_avv = f"[Avvallato da {resp_nome}]"

        parti_nota = []
        if (req.note or '').strip():
            parti_nota.append(req.note.strip())
        parti_nota.append(tag_avv)
        if nota_resp_clean:
            parti_nota.append(f"Nota: {nota_resp_clean}")
        nota_tt = " — ".join(parti_nota)

        tt = crea_timetracking_da_ore_extra(
            dipendente=req.dipendente,
            cliente=req.cliente,
            data_giorno=req.data,
            ore_dec=ore_finali,
            note=nota_tt,
            is_validated=bool(req.convalida_subito),
            source='ADMIN',
        )

        req.stato = 'MODIFICATA_E_APPROVATA' if is_modified else 'APPROVATA'
        req.ore_approvate = ore_finali
        req.timetracking = tt
        if nota_resp_clean:
            req.nota_responsabile = nota_resp_clean
        req.data_risposta = timezone.now()
        req.letto_da_richiedente = False
        req.save(update_fields=[
            'stato', 'ore_approvate', 'timetracking',
            'nota_responsabile', 'data_risposta', 'letto_da_richiedente',
        ])

    # Notifica richiedente fuori dalla transazione
    esito_lbl = (
        "✏️ *ORE EXTRA MODIFICATE E AVVALLATE*"
        if req.stato == 'MODIFICATA_E_APPROVATA'
        else "✅ *ORE EXTRA AVVALLATE*"
    )
    _notifica_esito_avvallo_ore_extra_al_richiedente(req, esito_lbl)

    return {
        'ok': True,
        'richiesta': req,
        'timetracking': tt,
        'is_modified': is_modified,
        'ore_finali': ore_finali,
        'ore_hhmm': ore_fin_hhmm,
        'message': (
            f"Ore extra ({ore_fin_hhmm}) {'modificate e ' if is_modified else ''}avvallate e registrate "
            f"per {req.dipendente.cognome} {req.dipendente.nome} il {req.data.strftime('%d/%m/%Y')}."
        ),
    }


def rifiuta_richiesta_avvallo_ore_extra(
    richiesta_id,
    nota_responsabile='',
    source='PORTALE',
    attore=None,
):
    """Rifiuta una RichiestaAvvalloOreExtra senza creare TimeTracking."""
    from django.db import transaction
    from .models import RichiestaAvvalloOreExtra

    nota_resp_clean = (nota_responsabile or '').strip()

    with transaction.atomic():
        req = (
            RichiestaAvvalloOreExtra.objects.select_for_update()
            .select_related('dipendente', 'cliente', 'responsabile', 'richiesto_da')
            .filter(pk=int(richiesta_id))
            .first()
        )
        if not req:
            return {'ok': False, 'error': 'Richiesta di avvallo non trovata.'}

        if req.stato != 'IN_ATTESA':
            return {
                'ok': False,
                'already_processed': True,
                'richiesta': req,
                'error': f"Questa richiesta risulta già gestita ({req.get_stato_display()}).",
            }

        req.stato = 'RIFIUTATA'
        if nota_resp_clean:
            req.nota_responsabile = nota_resp_clean
        req.data_risposta = timezone.now()
        req.letto_da_richiedente = False
        req.save(update_fields=['stato', 'nota_responsabile', 'data_risposta', 'letto_da_richiedente'])

    _notifica_esito_avvallo_ore_extra_al_richiedente(req, "❌ *ORE EXTRA RIFIUTATE*")

    return {
        'ok': True,
        'richiesta': req,
        'message': f"Richiesta di avvallo per {req.dipendente.cognome} {req.dipendente.nome} rifiutata.",
    }


def aggiorna_nota_rifiuto_avvallo_ore_extra(richiesta_id, nota_responsabile):
    """Salva una motivazione aggiuntiva su una richiesta già rifiutata e notifica il richiedente."""
    from .models import RichiestaAvvalloOreExtra

    nota_clean = (nota_responsabile or '').strip()
    req = (
        RichiestaAvvalloOreExtra.objects.select_related('dipendente', 'cliente', 'responsabile', 'richiesto_da')
        .filter(pk=int(richiesta_id))
        .first()
    )
    if not req:
        return {'ok': False, 'error': 'Richiesta non trovata.'}
    if req.stato != 'RIFIUTATA':
        return {'ok': False, 'error': 'La richiesta non è in stato rifiutata.'}

    req.nota_responsabile = nota_clean
    req.save(update_fields=['nota_responsabile'])
    if nota_clean:
        _notifica_esito_avvallo_ore_extra_al_richiedente(req, "📝 *MOTIVAZIONE RIFIUTO ORE EXTRA*")

    return {'ok': True, 'richiesta': req}


def annulla_richiesta_avvallo_ore_extra(richiesta_id):
    """Annulla una richiesta in attesa prima che venga evasa."""
    from django.db import transaction
    from .models import RichiestaAvvalloOreExtra

    with transaction.atomic():
        req = RichiestaAvvalloOreExtra.objects.select_for_update().filter(pk=int(richiesta_id)).first()
        if not req:
            return {'ok': False, 'error': 'Richiesta non trovata.'}
        if req.stato != 'IN_ATTESA':
            return {'ok': False, 'error': f"Impossibile annullare: stato attuale {req.get_stato_display()}."}
        req.stato = 'ANNULLATA'
        req.data_risposta = timezone.now()
        req.save(update_fields=['stato', 'data_risposta'])

    return {'ok': True, 'richiesta': req, 'message': 'Richiesta di avvallo annullata.'}





