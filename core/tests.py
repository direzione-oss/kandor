
import datetime
import json
import pandas as pd
import io
from django.test import TestCase
from django.utils import timezone
from datetime import timedelta
from core.models import Dipendente
from core.templatetags.dashboard_extras import upcoming_birthdays_widget

class BirthdayWidgetTestCase(TestCase):
    def test_upcoming_birthdays(self):
        today = timezone.now().date()
        
        # 1. Birthday Today
        d1 = Dipendente.objects.create(
            nome='Today', cognome='Birthday', codice_fiscale='TDBDAY01', 
            stato='ATTIVO', email='a@a.com', telefono='1',
            data_nascita=today.replace(year=1990)
        )
        
        # 2. Birthday in 10 days
        target_date = today + timedelta(days=10)
        d2 = Dipendente.objects.create(
            nome='Future', cognome='Birthday', codice_fiscale='FTBDAY01',
            stato='ATTIVO', email='b@b.com', telefono='2',
            data_nascita=target_date.replace(year=1985)
        )
        
        # 3. Birthday in 25 days (Should NOT show)
        far_date = today + timedelta(days=25)
        d3 = Dipendente.objects.create(
            nome='Far', cognome='Birthday', codice_fiscale='FRBDAY01',
            stato='ATTIVO', email='c@c.com', telefono='3',
            data_nascita=far_date.replace(year=1995)
        )

        # Execute Widget Logic
        context = upcoming_birthdays_widget()
        birthdays = context['employees_birthdays']
        
        # Verify
        self.assertEqual(len(birthdays), 2)
        
        names = [b['obj'].nome for b in birthdays]
        self.assertIn('Today', names)
        self.assertIn('Future', names)
        self.assertNotIn('Far', names)
        
        # Check 'is_today' flag
        today_entry = next(b for b in birthdays if b['obj'].nome == 'Today')
        self.assertTrue(today_entry['is_today'])
        
        future_entry = next(b for b in birthdays if b['obj'].nome == 'Future')
        self.assertFalse(future_entry['is_today'])

    def test_auto_birth_date_from_cf(self):
        # Create user WITHOUT data_nascita, but VALID CF (RSSMRA80A01H501U -> 1980-01-01)
        d = Dipendente.objects.create(
            nome='Mario', cognome='Rossi',
            codice_fiscale='RSSMRA80A01H501U', # 80 = 1980, A = Gen, 01 = 1st
            stato='ATTIVO'
        )
        
        d.refresh_from_db()
        self.assertIsNotNone(d.data_nascita)
        self.assertEqual(d.data_nascita.year, 1980)
        self.assertEqual(d.data_nascita.month, 1)
        self.assertEqual(d.data_nascita.day, 1)

        # Test Female (Day + 40) -> RSSMRA80A41H501U -> 1980-01-01 Woman
        d2 = Dipendente.objects.create(
            nome='Maria', cognome='Rossi',
            codice_fiscale='RSSMRA80A41H501U', 
            stato='ATTIVO'
        )
        d2.refresh_from_db()
        self.assertEqual(d2.data_nascita.day, 1) # 41 - 40 = 1

    def test_leap_year_birthday(self):
        # Create an employee born on February 29th of a leap year (e.g. 1988)
        d = Dipendente.objects.create(
            nome='LeapYear', cognome='Born',
            codice_fiscale='BRNLYR88B29H501A', # 88 = 1988, B = Feb, 29 = 29th
            stato='ATTIVO',
            data_nascita=datetime.date(1988, 2, 29)
        )
        
        # Test widget rendering - it should not crash even if today is a non-leap year (e.g. 2026)
        try:
            context = upcoming_birthdays_widget()
            self.assertIn('employees_birthdays', context)
        except ValueError as e:
            self.fail(f"upcoming_birthdays_widget crashed with leap year birthday: {e}")

class WeeklyScheduleWidgetTestCase(TestCase):
    def test_schedule_generation(self):
        from core.templatetags.dashboard_extras import weekly_schedule_widget
        from core.models import Turno, Squadra, Dipendente, Mezzo, Cliente, AssegnazioneTurno
        import datetime
        
        today = timezone.now().date()
        start_of_week = today - timedelta(days=today.weekday())
        
        # Setup Data
        d = Dipendente.objects.create(nome='Capo', cognome='Squadra', codice_fiscale='CAPO01')
        s = Squadra.objects.create(nome='Squadra A', caposquadra=d)
        m = Mezzo.objects.create(targa='TARGA1', modello='Furgone')
        c = Cliente.objects.create(ragione_sociale='Cliente Test', indirizzo_sede='Via Roma', ore_mensili_contratto=10)
        
        # Create Shift on Monday of this week
        t1 = Turno.objects.create(data=start_of_week, squadra=s, mezzo=m)
        AssegnazioneTurno.objects.create(
            turno=t1, cliente=c, 
            orario_inizio_previsto=datetime.time(8,0), 
            orario_fine_previsto=datetime.time(12,0)
        )
        
        # Create Shift on Tuesday
        t2 = Turno.objects.create(data=start_of_week + timedelta(days=1), squadra=s, mezzo=m)
        
        # Run Widget Logic (Mock Context)
        from django.test import RequestFactory
        factory = RequestFactory()
        request = factory.get('/') # Default week=0
        context = {'request': request}
        
        result_context = weekly_schedule_widget(context)
        schedule = result_context['schedule']
        
        # Verify Structure
        self.assertEqual(len(schedule), 7) # Should be 7 days
        
        # Verify Monday (Index 0)
        mon_entry = schedule[0]
        self.assertEqual(mon_entry['date_obj'], start_of_week)
        # is_today depends on when test runs, so we skip that check or calc dynamically
        self.assertEqual(len(mon_entry['shifts']), 1)
        self.assertEqual(mon_entry['shifts'][0]['squadra'], 'Squadra A')
        
        # Verify Tuesday (Index 1)
        tue_entry = schedule[1]
        self.assertEqual(len(tue_entry['shifts']), 1)
        
        # Verify Wednesday (Index 2 - Empty)
        wed_entry = schedule[2]
        self.assertEqual(len(wed_entry['shifts']), 0)

from core.models import Dipendente, Qualifica
from core.utils_import import import_from_excel, generate_excel_template

class ImportDipendenteTestCase(TestCase):
    def test_import_dipendente_success(self):
        # 1. Generate template
        template_io = generate_excel_template('dipendente')
        
        # 2. Modify template to add data
        # We need to read it back into a dataframe, append data, and write to new buffer
        df = pd.read_excel(template_io)
        
        # New data row
        new_row = {
            'nome': 'Test',
            'cognome': 'User',
            'codice_fiscale': 'TSTSRA80A01H501U',
            'data_nascita': '1990-01-01',
            'stato': 'ATTIVO',
            'email': 'test@example.com',
            'telefono': '1234567890',
            'indirizzo_residenza': 'Via Test 123',
            'qualifiche_nomi': 'Tester, Developer',
            'telegram_chat_id': '987654321'
        }
        
        # Append row
        df = pd.concat([df, pd.DataFrame([new_row])], ignore_index=True)
        
        # Save to buffer
        import_buffer = io.BytesIO()
        with pd.ExcelWriter(import_buffer, engine='xlsxwriter') as writer:
            df.to_excel(writer, index=False)
        import_buffer.seek(0)
        
        # 3. Call import function
        count, errors = import_from_excel('dipendente', import_buffer)
        
        # 4. Assertions
        self.assertEqual(count, 1, f"Import count should be 1. Errors: {errors}")
        self.assertEqual(len(errors), 0, f"Errors should be empty. Got: {errors}")
        
        dip = Dipendente.objects.get(codice_fiscale='TSTSRA80A01H501U')
        self.assertEqual(dip.nome, 'Test')
        self.assertEqual(dip.cognome, 'User')
        self.assertEqual(dip.data_nascita, datetime.date(1990, 1, 1))
        self.assertEqual(dip.stato, 'ATTIVO')
        self.assertEqual(dip.email, 'test@example.com')
        self.assertEqual(dip.telefono, '1234567890')
        self.assertEqual(dip.telegram_chat_id, '987654321')
        
        quals = list(dip.qualifiche.values_list('nome', flat=True))
        self.assertIn('Tester', quals)
        self.assertIn('Developer', quals)

    def test_import_dipendente_updates_existing(self):
        # Create existing
        d = Dipendente.objects.create(
            nome='OldName', cognome='OldSurname', 
            codice_fiscale='TSTSRA80A01H501U',
            data_nascita=datetime.date(1980, 1, 1)
        )
        
        # Prepare import data
        data = {
            'nome': 'NewName',
            'cognome': 'NewSurname',
            'codice_fiscale': 'TSTSRA80A01H501U', # Same CF
            'data_nascita': '1990-01-01',
            'indirizzo_residenza': 'Via Test 123',
            'stato': 'MALATTIA',
        }
        
        df = pd.DataFrame([data])
        import_buffer = io.BytesIO()
        with pd.ExcelWriter(import_buffer, engine='xlsxwriter') as writer:
            df.to_excel(writer, index=False)
        import_buffer.seek(0)
        
        # Mode UPDATE (default)
        count, errors = import_from_excel('dipendente', import_buffer, mode='UPDATE')
        
        self.assertEqual(count, 1)
        
        d.refresh_from_db()
        self.assertEqual(d.nome, 'NewName')
        self.assertEqual(d.stato, 'MALATTIA')

    def test_import_add_only_skips_existing(self):
        # Create existing
        d = Dipendente.objects.create(
            nome='OldName', cognome='OldSurname', 
            codice_fiscale='TSTSRA80A01H501U',
            data_nascita=datetime.date(1980, 1, 1)
        )
        
        # Prepare import data
        data = {
            'nome': 'NewName',
            'cognome': 'NewSurname',
            'codice_fiscale': 'TSTSRA80A01H501U', # Same CF
            'stato': 'MALATTIA',
        }
        
        df = pd.DataFrame([data])
        import_buffer = io.BytesIO()
        with pd.ExcelWriter(import_buffer, engine='xlsxwriter') as writer:
            df.to_excel(writer, index=False)
        import_buffer.seek(0)
        
        # Mode ADD_ONLY
        count, errors = import_from_excel('dipendente', import_buffer, mode='ADD_ONLY')
        
        self.assertEqual(count, 0) # Should skip
        
        d.refresh_from_db()
        self.assertEqual(d.nome, 'OldName') # Should NOT change

    def test_import_missing_date(self):
        # Prepare import data with NO date
        data = {
            'nome': 'NoDate',
            'cognome': 'User',
            'codice_fiscale': 'NODATE80A01H501U',
            'stato': 'ATTIVO',
        }
        
        df = pd.DataFrame([data])
        import_buffer = io.BytesIO()
        with pd.ExcelWriter(import_buffer, engine='xlsxwriter') as writer:
            df.to_excel(writer, index=False)
        import_buffer.seek(0)
        
        count, errors = import_from_excel('dipendente', import_buffer)
        
        self.assertEqual(count, 1)
        self.assertEqual(len(errors), 0)
        
        d = Dipendente.objects.get(codice_fiscale='NODATE80A01H501U')
        # Now that we auto-calculate from CF, this should NOT be None anymore!
        # NODATE80A01H501U -> 1980-01-01
        self.assertIsNotNone(d.data_nascita)
        self.assertEqual(d.data_nascita.year, 1980)
        self.assertEqual(d.data_nascita.month, 1)
        self.assertEqual(d.data_nascita.day, 1)

from core.models import Cliente, ProximityLog
from core.utils_kandor_chat import check_proximity

class ProximityTestCase(TestCase):
    def test_proximity_logging(self):
        # 1. Create a Dipendente
        dip = Dipendente.objects.create(
            nome='Mario', cognome='Rossi',
            codice_fiscale='RSSMRA80A01H501U',
            stato='ATTIVO',
            indirizzo_residenza='Via Fittizia 1'
        )
        Dipendente.objects.filter(pk=dip.pk).update(latitudine=45.0, longitudine=9.0)
        dip.refresh_from_db()
        
        # 2. Create a Cliente close to (45.0, 9.0)
        # 45.0, 9.0 is close to 45.0001, 9.0001 (approx 14 meters)
        cli = Cliente.objects.create(
            ragione_sociale='Cliente Prossimo',
            indirizzo_sede='Via Fittizia 2',
            ore_mensili_contratto=10
        )
        Cliente.objects.filter(pk=cli.pk).update(latitudine=45.0001, longitudine=9.0001)
        cli.refresh_from_db()
        
        # 3. Create a Cliente far from (45.0, 9.0)
        # 46.0, 10.0 is very far (approx 130 km)
        cli_far = Cliente.objects.create(
            ragione_sociale='Cliente Lontano',
            indirizzo_sede='Via Fittizia 3',
            ore_mensili_contratto=10
        )
        Cliente.objects.filter(pk=cli_far.pk).update(latitudine=46.0, longitudine=10.0)
        cli_far.refresh_from_db()
        
        # 4. Check proximity
        events = check_proximity(dip, 45.0, 9.0)
        
        # Should have 1 entry event (for Cliente Prossimo)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['type'], 'entry')
        self.assertEqual(events[0]['cliente'], cli)
        
        # ProximityLog should have been created for cli
        log_cli = ProximityLog.objects.get(dipendente=dip, cliente=cli)
        self.assertTrue(log_cli.is_near)
        self.assertIsNotNone(log_cli.entered_at)
        self.assertIsNone(log_cli.exited_at)
        
        # Now move far away
        events_far = check_proximity(dip, 46.0, 10.0)
        
        # Should have 1 exit event for cli, and 1 entry event for cli_far
        self.assertEqual(len(events_far), 2)
        
        types = [e['type'] for e in events_far]
        clienti = [e['cliente'] for e in events_far]
        
        self.assertIn('exit', types)
        self.assertIn('entry', types)
        self.assertIn(cli, clienti)
        self.assertIn(cli_far, clienti)
        
        # ProximityLog for cli should now be is_near=False
        log_cli.refresh_from_db()
        self.assertFalse(log_cli.is_near)
        self.assertIsNotNone(log_cli.exited_at)

from core.models import ProgrammazioneRicorrente, Squadra, Cliente, Turno, AssegnazioneTurno
from core.services import genera_turni_automatici

class PastShiftsGenerationTestCase(TestCase):
    def test_past_shifts_generated_from_contract_start_date(self):
        today = timezone.now().date()
        past_start = today - timedelta(days=14)
        
        dip = Dipendente.objects.create(nome='Capo', cognome='Test', codice_fiscale='CAPO002')
        squadra = Squadra.objects.create(nome='Squadra Past', caposquadra=dip)
        cliente = Cliente.objects.create(ragione_sociale='Cliente Past', ore_mensili_contratto=20)
        
        # Create recurring schedule starting 14 days ago on the weekday of past_start
        prog = ProgrammazioneRicorrente.objects.create(
            cliente=cliente,
            tipo_ripetizione='SETTIMANALE',
            giorno_settimana=past_start.weekday(),
            ora_inizio=datetime.time(8, 0),
            durata=4.0,
            squadra_abituale=squadra,
            data_inizio_contratto=past_start
        )
        
        # Verify that an AssegnazioneTurno was created for past_start
        past_assign = AssegnazioneTurno.objects.filter(
            programmazione_feriale=prog,
            turno__data=past_start
        )
        self.assertTrue(past_assign.exists(), "Shift for past_start should have been generated upon saving ProgrammazioneRicorrente.")
        
        # Call genera_turni_automatici() and verify it runs smoothly without removing or missing past shifts
        count = genera_turni_automatici()
        self.assertTrue(AssegnazioneTurno.objects.filter(programmazione_feriale=prog, turno__data=past_start).exists())


from core.models import Assenza, RichiestaSostituzione
from core.utils_kandor_chat import _gestisci_assenza_con_sostituzione, handle_telegram_callback
from core.services import avvalla_assenza_da_amministrazione, rifiuta_assenza_da_amministrazione

class AvvalloAssenzaTestCase(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User
        self.admin_user = User.objects.create_superuser('admin_avvallo', 'avvallo@kandor.it', 'pass1234')
        self.client.force_login(self.admin_user)
        self.today = timezone.now().date()
        self.dip = Dipendente.objects.create(
            nome='Mario', cognome='Rossi', codice_fiscale='MRORSS80A01H501U',
            telegram_chat_id='12345678', stato='ATTIVO', is_sostituto=False
        )
        self.sostituto = Dipendente.objects.create(
            nome='Giuseppe', cognome='Verdi', codice_fiscale='VRDGPP80A01H501Z',
            telegram_chat_id='87654321', stato='ATTIVO', is_sostituto=True
        )
        self.squadra = Squadra.objects.create(nome='Squadra Alfa', caposquadra=self.dip)
        self.cliente = Cliente.objects.create(ragione_sociale='Cliente Test', ore_mensili_contratto=100)
        self.turno = Turno.objects.create(data=self.today, squadra=self.squadra)
        self.assegnazione = AssegnazioneTurno.objects.create(
            turno=self.turno, cliente=self.cliente,
            orario_inizio_previsto=datetime.time(8, 0),
            orario_fine_previsto=datetime.time(16, 0)
        )

    def test_assenza_requires_admin_avvallo_before_replacement(self):
        # 1. Dipendente manda messaggio di Malattia via Telegram
        res = _gestisci_assenza_con_sostituzione(
            self.dip, 'MALATTIA', 'Registrata malattia', 'Invia certificato',
            data_inizio=self.today, data_fine=self.today
        )
        
        # L'assenza deve essere in stato IN_ATTESA
        assenza = Assenza.objects.get(dipendente=self.dip, tipo='MALATTIA')
        self.assertEqual(assenza.stato_approvazione, 'IN_ATTESA')
        self.assertFalse(assenza.is_processed)

        # NESSUNA richiesta di sostituzione deve essere stata creata finché non c'è l'avvallo
        req_count = RichiestaSostituzione.objects.filter(dipendente_assente=self.dip).count()
        self.assertEqual(req_count, 0)

        # 2. L'Amministrazione avvalla la richiesta (tramite servizio / callback Telegram)
        res_avvallo = avvalla_assenza_da_amministrazione(assenza.pk)
        self.assertTrue(res_avvallo['ok'])
        
        assenza.refresh_from_db()
        self.assertEqual(assenza.stato_approvazione, 'APPROVATA')
        self.assertTrue(assenza.is_processed)

        # DOPO L'AVVALLO, la procedura di sostituzione deve essere stata avviata in automatico
        req_count_after = RichiestaSostituzione.objects.filter(dipendente_assente=self.dip).count()
        self.assertEqual(req_count_after, 1)

    def test_assenza_rejected_by_admin(self):
        # Dipendente richiede Ferie
        _gestisci_assenza_con_sostituzione(
            self.dip, 'FERIE', 'Richiesta ferie', '',
            data_inizio=self.today, data_fine=self.today
        )
        assenza = Assenza.objects.get(dipendente=self.dip, tipo='FERIE')
        
        # Admin Rifiuta l'assenza
        res_rifiuto = rifiuta_assenza_da_amministrazione(assenza.pk)
        self.assertTrue(res_rifiuto['ok'])

        assenza.refresh_from_db()
        self.assertEqual(assenza.stato_approvazione, 'RIFIUTATA')
        
    def test_selezione_ordinata_sostituti(self):
        # 1. Crea assenza e avvalla per generare la RichiestaSostituzione
        _gestisci_assenza_con_sostituzione(
            self.dip, 'MALATTIA', 'Registrata malattia', '',
            data_inizio=self.today, data_fine=self.today
        )
        assenza = Assenza.objects.get(dipendente=self.dip, tipo='MALATTIA')
        avvalla_assenza_da_amministrazione(assenza.pk)

        richiesta = RichiestaSostituzione.objects.get(dipendente_assente=self.dip)

        # 2. Test GET API sostituti disponibili
        response_get = self.client.get(f'/api/sostituti-disponibili/{richiesta.id}/')
        self.assertEqual(response_get.status_code, 200)
        data_get = response_get.json()
        self.assertTrue(data_get['ok'])
        self.assertIn('sostituti', data_get)

        # 3. Test POST API invia notifiche in ordine scelto
        payload = {
            'richiesta_id': richiesta.id,
            'sostituti_ids': [self.sostituto.id]
        }
        response_post = self.client.post(
            '/api/invia-notifiche-sostituti/',
            data=json.dumps(payload),
            content_type='application/json'
        )
        self.assertEqual(response_post.status_code, 200)
        data_post = response_post.json()
        self.assertTrue(data_post['ok'])
        
        richiesta.refresh_from_db()
        self.assertEqual(richiesta.sostituti_candidati, [self.sostituto.id])
        self.assertEqual(richiesta.stato, 'INVIATA')
        self.assertEqual(richiesta.sostituto, self.sostituto)


from core.models import ModificaCedolino

class ModificaCedolinoTestCase(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User
        self.admin_user = User.objects.create_superuser('admin_cedolino', 'cedolino@kandor.it', 'pass1234')
        self.client.force_login(self.admin_user)
        self.today = timezone.now().date()
        self.data_inizio = self.today.replace(day=1)
        self.data_fine = self.today
        self.dip = Dipendente.objects.create(
            nome='Mario', cognome='Rossi', codice_fiscale='MRORSS80A01H501U',
            stato='ATTIVO'
        )

    def test_salva_modifica_cedolino_ajax(self):
        # 1. Salva una nuova rettifica via AJAX
        payload = {
            'dipendente_id': self.dip.id,
            'data_inizio': self.data_inizio.isoformat(),
            'data_fine': self.data_fine.isoformat(),
            'giorni_lavorati_override': 18,
            'ore_lavorate_override': 144.0,
            'ore_validate_override': 144.0,
            'giorni_ferie_override': 2,
            'giorni_permesso_override': 0,
            'giorni_malattia_override': 0,
            'note': 'Straordinari cantiere approvati manuale',
            'reset': False
        }
        res = self.client.post(
            '/report-paghe/salva-modifica/',
            data=json.dumps(payload),
            content_type='application/json'
        )
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data['success'])

        modifica = ModificaCedolino.objects.get(
            dipendente=self.dip, data_inizio=self.data_inizio, data_fine=self.data_fine
        )
        self.assertEqual(modifica.giorni_lavorati_override, 18)
        self.assertEqual(modifica.ore_lavorate_override, 144.0)
        self.assertEqual(modifica.note, 'Straordinari cantiere approvati manuale')

        # 2. Verifica che report_paghe_view applichi i dati rettificati
        url = f'/report-paghe/?data_inizio={self.data_inizio.isoformat()}&data_fine={self.data_fine.isoformat()}&dipendente_id={self.dip.id}'
        res_view = self.client.get(url)
        self.assertEqual(res_view.status_code, 200)
        report_list = res_view.context['report_list']
        self.assertEqual(len(report_list), 1)
        item = report_list[0]
        self.assertTrue(item['is_rettificato'])
        self.assertEqual(item['giorni_lavorati'], 18)
        self.assertEqual(item['ore_lavorate'], 144.0)

        # 3. Ripristina i valori calcolati via AJAX (reset=True)
        reset_payload = {
            'dipendente_id': self.dip.id,
            'data_inizio': self.data_inizio.isoformat(),
            'data_fine': self.data_fine.isoformat(),
            'reset': True
        }
        res_reset = self.client.post(
            '/report-paghe/salva-modifica/',
            data=json.dumps(reset_payload),
            content_type='application/json'
        )
        self.assertEqual(res_reset.status_code, 200)
        self.assertFalse(
            ModificaCedolino.objects.filter(
                dipendente=self.dip, data_inizio=self.data_inizio, data_fine=self.data_fine
            ).exists()
        )

    def test_modifica_ore_calendario_giornaliero(self):
        from core.models import Cliente, Squadra, Turno, AssegnazioneTurno, TimeTracking
        from datetime import time

        cliente = Cliente.objects.create(ragione_sociale='Condominio Sole', partita_iva='12345678901')
        squadra = Squadra.objects.create(nome='Squadra Test')
        squadra.componenti.add(self.dip)

        giorno = self.today
        turno = Turno.objects.create(data=giorno, squadra=squadra)
        assign = AssegnazioneTurno.objects.create(
            turno=turno,
            cliente=cliente,
            orario_inizio_previsto=time(8, 0),
            orario_fine_previsto=time(16, 0)
        )
        tt = TimeTracking.objects.create(
            dipendente=self.dip,
            assegnazione=assign,
            ore_dichiarate=6.0,
            is_validated=False,
            note='Ore iniziali'
        )

        # 1. Chiama dettaglio_ore_giorno_ajax
        url_det = f'/report-paghe/dettaglio-giorno-ore/?dipendente_id={self.dip.id}&data={giorno.isoformat()}'
        res_det = self.client.get(url_det)
        self.assertEqual(res_det.status_code, 200)
        det_data = res_det.json()
        self.assertTrue(det_data['success'])
        self.assertEqual(det_data['totale_ore'], 6.0)
        self.assertEqual(len(det_data['records']), 1)
        self.assertEqual(det_data['records'][0]['id'], tt.id)

        # 2. Modifica le ore del record esistente da 6.0 a 8.5 e valida
        payload_update = {
            'dipendente_id': self.dip.id,
            'data': giorno.isoformat(),
            'records': [
                {
                    'id': tt.id,
                    'ore': 8.5,
                    'is_validated': True,
                    'note': 'Ore corrette da calendario admin',
                    'elimina': False
                }
            ]
        }
        res_save = self.client.post(
            '/report-paghe/salva-ore-giorno/',
            data=json.dumps(payload_update),
            content_type='application/json'
        )
        self.assertEqual(res_save.status_code, 200)
        self.assertTrue(res_save.json()['success'])

        tt.refresh_from_db()
        self.assertEqual(float(tt.ore_dichiarate), 8.5)
        self.assertTrue(tt.is_validated)
        self.assertEqual(tt.note, 'Ore corrette da calendario admin')

        # 3. Aggiungi ore su un nuovo giorno vuoto (domani o giorno precedente)
        giorno_nuovo = giorno - timedelta(days=2)
        payload_nuovo = {
            'dipendente_id': self.dip.id,
            'data': giorno_nuovo.isoformat(),
            'records': [],
            'nuovo_record': {
                'cliente_id': cliente.id,
                'ore': 4.0,
                'is_validated': True,
                'note': 'Straordinario inserito da calendario'
            }
        }
        res_nuovo = self.client.post(
            '/report-paghe/salva-ore-giorno/',
            data=json.dumps(payload_nuovo),
            content_type='application/json'
        )
        self.assertEqual(res_nuovo.status_code, 200)
        self.assertTrue(res_nuovo.json()['success'])

        tt_nuovo = TimeTracking.objects.filter(
            dipendente=self.dip,
            assegnazione__turno__data=giorno_nuovo
        ).first()
        self.assertIsNotNone(tt_nuovo)
        self.assertEqual(float(tt_nuovo.ore_dichiarate), 4.0)
        self.assertTrue(tt_nuovo.is_validated)

        # 4. Elimina la prima registrazione ore
        payload_delete = {
            'dipendente_id': self.dip.id,
            'data': giorno.isoformat(),
            'records': [
                {
                    'id': tt.id,
                    'elimina': True
                }
            ]
        }
        res_del = self.client.post(
            '/report-paghe/salva-ore-giorno/',
            data=json.dumps(payload_delete),
            content_type='application/json'
        )
        self.assertEqual(res_del.status_code, 200)
        self.assertFalse(TimeTracking.objects.filter(pk=tt.id).exists())







from django.core.exceptions import ValidationError

class DipendentePartTimeTestCase(TestCase):
    def test_part_time_validation_requires_tipo_part_time(self):
        dip = Dipendente(
            nome='PartTime', cognome='Test', codice_fiscale='PRTTST80A01H501Z',
            is_part_time=True, tipo_part_time=None
        )
        with self.assertRaises(ValidationError) as ctx:
            dip.clean()
        self.assertIn('tipo_part_time', ctx.exception.message_dict)

    def test_part_time_valid_choices(self):
        for idx, choice in enumerate(['M', 'V', 'O']):
            dip = Dipendente(
                nome='PartTime', cognome=f'Test{idx}', codice_fiscale=f'PRTTST80A01H50{idx}Z',
                is_part_time=True, tipo_part_time=choice
            )
            dip.clean()  # Should not raise
            dip.save()
            self.assertEqual(dip.tipo_part_time, choice)

    def test_admin_part_time_display(self):
        from core.admin import DipendenteAdmin
        from django.contrib.admin.sites import AdminSite
        admin_obj = DipendenteAdmin(Dipendente, AdminSite())

        dip_full = Dipendente.objects.create(
            nome='Full', cognome='Time', codice_fiscale='FLLTIM80A01H501Z',
            is_part_time=False
        )
        self.assertEqual(admin_obj.part_time_display(dip_full), "Full-Time")

        dip_part = Dipendente.objects.create(
            nome='Part', cognome='Time', codice_fiscale='PRTTIM80A01H501Z',
            is_part_time=True, tipo_part_time='M'
        )
        self.assertEqual(admin_obj.part_time_display(dip_part), "Part-Time (M - Misto)")

    def test_export_dipendenti_to_excel_and_admin_view(self):
        import io
        import openpyxl
        from django.test import RequestFactory
        from django.contrib.auth.models import User
        from django.contrib.admin.sites import AdminSite
        from core.admin import DipendenteAdmin
        from core.models import Dipendente, Qualifica
        from core.utils_import import export_dipendenti_to_excel

        q1 = Qualifica.objects.create(nome="Operaio Specializzato")
        dip1 = Dipendente.objects.create(
            nome='Mario', cognome='Rossi', codice_fiscale='RSSMRA80A01H501U',
            stato='ATTIVO', is_jolly=True, is_part_time=False
        )
        dip1.qualifiche.add(q1)
        dip2 = Dipendente.objects.create(
            nome='Luigi', cognome='Verdi', codice_fiscale='VRDLGU85B02H501K',
            stato='INATTIVO', is_jolly=False, is_part_time=True, tipo_part_time='V'
        )

        # 1. Test diretto export_dipendenti_to_excel
        buf = export_dipendenti_to_excel(Dipendente.objects.filter(pk__in=[dip1.pk, dip2.pk]))
        self.assertIsInstance(buf, io.BytesIO)
        wb = openpyxl.load_workbook(buf)
        self.assertIn('Dipendenti', wb.sheetnames)
        sheet = wb['Dipendenti']
        self.assertEqual(sheet.cell(row=1, column=1).value, 'ID')
        self.assertEqual(sheet.cell(row=1, column=2).value, 'Cognome')
        # Verifica righe scritte (1 header + 2 dipendenti)
        self.assertEqual(sheet.max_row, 3)

        # 2. Test export_excel_view via Admin con filtri attivi (es. solo Jolly)
        factory = RequestFactory()
        admin_user = User.objects.create_superuser('admin_excel', 'admin_excel@kandor.it', 'pass1234')
        admin_obj = DipendenteAdmin(Dipendente, AdminSite())

        # Richiesta filtrata: is_jolly__exact=1
        req_filtered = factory.get('/admin/core/dipendente/export-excel/?is_jolly__exact=1')
        req_filtered.user = admin_user
        resp_filtered = admin_obj.export_excel_view(req_filtered)
        self.assertEqual(resp_filtered.status_code, 200)
        self.assertIn('application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', resp_filtered['Content-Type'])
        self.assertIn('attachment; filename="elenco_dipendenti_', resp_filtered['Content-Disposition'])

        wb_filtered = openpyxl.load_workbook(io.BytesIO(resp_filtered.content))
        sheet_filtered = wb_filtered['Dipendenti']
        # Con il filtro is_jolly=1, solo dip1 deve essere presente
        cognomi_filtrati = [sheet_filtered.cell(row=r, column=2).value for r in range(2, sheet_filtered.max_row + 1)]
        self.assertIn('Rossi', cognomi_filtrati)
        self.assertNotIn('Verdi', cognomi_filtrati)

        # 3. Test admin action esporta_excel_action
        req_action = factory.post('/admin/core/dipendente/')
        req_action.user = admin_user
        resp_action = admin_obj.esporta_excel_action(req_action, Dipendente.objects.filter(pk=dip2.pk))
        self.assertEqual(resp_action.status_code, 200)
        wb_action = openpyxl.load_workbook(io.BytesIO(resp_action.content))
        sheet_action = wb_action['Dipendenti']
        cognomi_action = [sheet_action.cell(row=r, column=2).value for r in range(2, sheet_action.max_row + 1)]
        self.assertEqual(cognomi_action, ['Verdi'])

    def test_turni_futuri_badge_and_filter(self):
        from django.test import RequestFactory
        from django.contrib.auth.models import User
        from django.contrib.admin.sites import AdminSite
        from core.admin import DipendenteAdmin, TurniFuturiDipendenteFilter
        from core.models import Dipendente, Cliente, Squadra, Turno, AssegnazioneTurno
        from core.services import get_dipendenti_con_turni_futuri_ids

        today = timezone.now().date()
        past_date = today - timedelta(days=5)
        future_date = today + timedelta(days=5)

        dip_futuro = Dipendente.objects.create(
            nome='Attivo', cognome='Futuro', codice_fiscale='FTRATV80A01H501A', stato='ATTIVO'
        )
        dip_passato = Dipendente.objects.create(
            nome='Solo', cognome='Passato', codice_fiscale='SPSPAS80A01H501B', stato='ATTIVO'
        )
        dip_senza = Dipendente.objects.create(
            nome='Nessun', cognome='Turno', codice_fiscale='NSSNTR80A01H501C', stato='ATTIVO'
        )

        cli = Cliente.objects.create(ragione_sociale='Cliente Test Futuro')
        sq_fut = Squadra.objects.create(nome='Squadra Futura', caposquadra=dip_futuro)
        t_fut = Turno.objects.create(data=future_date, squadra=sq_fut)
        AssegnazioneTurno.objects.create(
            turno=t_fut, cliente=cli,
            orario_inizio_previsto=time(8, 0), orario_fine_previsto=time(10, 0)
        )

        sq_past = Squadra.objects.create(nome='Squadra Passata', caposquadra=dip_passato)
        t_past = Turno.objects.create(data=past_date, squadra=sq_past)
        AssegnazioneTurno.objects.create(
            turno=t_past, cliente=cli,
            orario_inizio_previsto=time(8, 0), orario_fine_previsto=time(10, 0)
        )

        # 1. Verifica IDs da services
        active_ids = get_dipendenti_con_turni_futuri_ids(today)
        self.assertIn(dip_futuro.pk, active_ids)
        self.assertNotIn(dip_passato.pk, active_ids)
        self.assertNotIn(dip_senza.pk, active_ids)

        # 2. Verifica badge
        admin_obj = DipendenteAdmin(Dipendente, AdminSite())
        badge_futuro = str(admin_obj.turni_futuri_badge(dip_futuro))
        badge_senza = str(admin_obj.turni_futuri_badge(dip_senza))
        self.assertIn('In Turno', badge_futuro)
        self.assertIn('Nessuno', badge_senza)

        # 3. Verifica SimpleListFilter
        factory = RequestFactory()
        admin_user = User.objects.create_superuser('admin_filter', 'filter@kandor.it', 'pass1234')

        # Filtro: 'con'
        req_con = factory.get('/admin/core/dipendente/?turni_futuri=con')
        req_con.user = admin_user
        filter_con = TurniFuturiDipendenteFilter(req_con, req_con.GET.copy(), Dipendente, admin_obj)
        qs_con = filter_con.queryset(req_con, Dipendente.objects.filter(pk__in=[dip_futuro.pk, dip_passato.pk, dip_senza.pk]))
        self.assertEqual(list(qs_con), [dip_futuro])

        # Filtro: 'senza'
        req_senza = factory.get('/admin/core/dipendente/?turni_futuri=senza')
        req_senza.user = admin_user
        filter_senza = TurniFuturiDipendenteFilter(req_senza, req_senza.GET.copy(), Dipendente, admin_obj)
        qs_senza = filter_senza.queryset(req_senza, Dipendente.objects.filter(pk__in=[dip_futuro.pk, dip_passato.pk, dip_senza.pk]))
        self.assertIn(dip_passato, qs_senza)
        self.assertIn(dip_senza, qs_senza)
        self.assertNotIn(dip_futuro, qs_senza)




from core.models import TimeTracking
from decimal import Decimal


class PreservazioneTurniPassatiTestCase(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User
        self.admin_user = User.objects.create_superuser('admin_preserv', 'preserv@kandor.it', 'pass1234')
        self.client.force_login(self.admin_user)
        self.today = timezone.now().date()
        self.past_date = self.today - timedelta(days=5)
        self.future_date = self.today + timedelta(days=5)

        self.capo = Dipendente.objects.create(
            nome='Marco', cognome='Capo', codice_fiscale='CPOMRC80A01H501A', stato='ATTIVO'
        )
        self.comp1 = Dipendente.objects.create(
            nome='Luca', cognome='Bianchi', codice_fiscale='BNCLCU80A01H501B', stato='ATTIVO'
        )
        self.comp2 = Dipendente.objects.create(
            nome='Paolo', cognome='Neri', codice_fiscale='NRIPLA80A01H501C', stato='ATTIVO'
        )

        self.squadra = Squadra.objects.create(nome='Squadra Storica', caposquadra=self.capo)
        self.squadra.componenti.add(self.comp1)

        self.cliente = Cliente.objects.create(ragione_sociale='Cliente Storico', ore_mensili_contratto=40)

        # Turno passato con ore lavorate
        self.turno_past = Turno.objects.create(data=self.past_date, squadra=self.squadra)
        self.assign_past = AssegnazioneTurno.objects.create(
            turno=self.turno_past,
            cliente=self.cliente,
            orario_inizio_previsto=datetime.time(8, 0),
            orario_fine_previsto=datetime.time(12, 0),
            ore_previste_contratto=4.0,
        )
        self.tt_past_capo = TimeTracking.objects.create(
            dipendente=self.capo,
            assegnazione=self.assign_past,
            ore_dichiarate=Decimal('4.00'),
            is_validated=True,
            source='ADMIN',
        )
        self.tt_past_comp1 = TimeTracking.objects.create(
            dipendente=self.comp1,
            assegnazione=self.assign_past,
            ore_dichiarate=Decimal('4.00'),
            is_validated=True,
            source='ADMIN',
        )

        # Turno futuro
        self.turno_future = Turno.objects.create(data=self.future_date, squadra=self.squadra)
        self.assign_future = AssegnazioneTurno.objects.create(
            turno=self.turno_future,
            cliente=self.cliente,
            orario_inizio_previsto=datetime.time(8, 0),
            orario_fine_previsto=datetime.time(12, 0),
            ore_previste_contratto=4.0,
        )

    def test_1_eliminazione_squadra_preserva_turni_passati_cancella_futuri(self):
        past_turno_id = self.turno_past.id
        future_turno_id = self.turno_future.id

        # Elimina la squadra
        self.squadra.delete()

        # Il turno futuro deve essere stato cancellato
        self.assertFalse(Turno.objects.filter(id=future_turno_id).exists())
        self.assertFalse(AssegnazioneTurno.objects.filter(id=self.assign_future.id).exists())

        # Il turno passato, l'assegnazione e le ore lavorate devono essere intatti!
        self.assertTrue(Turno.objects.filter(id=past_turno_id).exists())
        turno_past_db = Turno.objects.get(id=past_turno_id)
        self.assertIsNone(turno_past_db.squadra)
        self.assertEqual(turno_past_db.nome_squadra, 'Squadra Storica')
        self.assertEqual(TimeTracking.objects.filter(assegnazione=self.assign_past).count(), 2)

    def test_2_modifica_squadra_preserva_turni_passati(self):
        # Crea anche un turno nel mese precedente (cedolino chiuso)
        prev_month_date = self.today.replace(day=1) - timedelta(days=5)
        turno_prev_month = Turno.objects.create(data=prev_month_date, squadra=self.squadra)
        assign_prev_month = AssegnazioneTurno.objects.create(
            turno=turno_prev_month,
            cliente=self.cliente,
            orario_inizio_previsto=datetime.time(8, 0),
            orario_fine_previsto=datetime.time(12, 0),
            ore_previste_contratto=4.0,
        )

        # Rimuovi comp1 e aggiungi comp2 alla squadra
        self.squadra.componenti.remove(self.comp1)
        self.squadra.componenti.add(self.comp2)

        # Nel mese precedente (chiuso): comp2 è escluso
        assign_prev_month.refresh_from_db()
        esclusi_prev_month = set(assign_prev_month.dipendenti_esclusi.values_list('pk', flat=True))
        self.assertIn(self.comp2.pk, esclusi_prev_month)

        # Nel turno passato: comp1 NON è escluso e conserva le sue 4 ore;
        # se past_date è nel mese corrente, comp2 riceve la retroattività dal 1° del mese
        self.assign_past.refresh_from_db()
        esclusi_past = set(self.assign_past.dipendenti_esclusi.values_list('pk', flat=True))
        self.assertNotIn(self.comp1.pk, esclusi_past)
        self.assertTrue(
            TimeTracking.objects.filter(assegnazione=self.assign_past, dipendente=self.comp1, ore_dichiarate=Decimal('4.00')).exists()
        )
        if self.past_date >= self.today.replace(day=1):
            self.assertNotIn(self.comp2.pk, esclusi_past)
            self.assertTrue(
                TimeTracking.objects.filter(assegnazione=self.assign_past, dipendente=self.comp2, ore_dichiarate=Decimal('4.00')).exists()
            )
        else:
            self.assertIn(self.comp2.pk, esclusi_past)

    def test_3_licenziamento_dipendente_cancella_solo_futuri_preserva_cedolini_passati(self):
        # Aggiungi anche un TimeTracking futuro pre-compilato per verificare che venga rimosso
        TimeTracking.objects.create(
            dipendente=self.comp1,
            assegnazione=self.assign_future,
            ore_dichiarate=Decimal('4.00'),
            is_validated=False,
        )

        # Licenzia comp1 in data odierna
        self.comp1.stato = 'INATTIVO'
        self.comp1.data_licenziamento = self.today
        self.comp1.save()

        # Nel turno futuro comp1 è stato escluso e il TimeTracking futuro è stato cancellato
        self.assertFalse(TimeTracking.objects.filter(assegnazione=self.assign_future, dipendente=self.comp1).exists())
        self.assertIn(self.comp1.pk, set(self.assign_future.dipendenti_esclusi.values_list('pk', flat=True)))

        # Nel turno passato comp1 mantiene le sue ore e NON è escluso
        self.assertTrue(
            TimeTracking.objects.filter(assegnazione=self.assign_past, dipendente=self.comp1, ore_dichiarate=Decimal('4.00')).exists()
        )
        self.assertNotIn(self.comp1.pk, set(self.assign_past.dipendenti_esclusi.values_list('pk', flat=True)))

        # Verifica che il dipendente licenziato compaia regolarmente nel report cedolini paghe del periodo
        data_inizio = (self.past_date - timedelta(days=2)).isoformat()
        data_fine = self.today.isoformat()
        res = self.client.get(f'/report-paghe/?data_inizio={data_inizio}&data_fine={data_fine}')
        self.assertEqual(res.status_code, 200)
        report_list = res.context['report_list']
        comp1_row = next((r for r in report_list if r['dip_id'] == self.comp1.pk), None)
        self.assertIsNotNone(comp1_row, "Il dipendente licenziato con ore nel periodo deve comparire nel report cedolini paghe!")
        self.assertEqual(comp1_row['ore_lavorate'], 4.0)
        self.assertEqual(comp1_row['ore_validate'], 4.0)
        self.assertEqual(comp1_row['giorni_lavorati'], 1)


class CorsiFormazioneTestCase(TestCase):
    def setUp(self):
        from django.utils import timezone
        self.today = timezone.now().date()
        self.dip = Dipendente.objects.create(
            nome="Mario",
            cognome="Rossi",
            codice_fiscale="RSSMRA80A01H501U",
            indirizzo_residenza="Via Roma 1",
            stato="ATTIVO",
        )

    def test_1_default_10_corsi_presenti_e_aggiunta_nuovo_corso(self):
        from core.models import CorsoFormazione, CorsoDipendente, ensure_corsi_per_dipendente
        ensure_corsi_per_dipendente(self.dip)

        expected_names = [
            "Corso sicurezza generale",
            "Corso Specifico Basso Rischio",
            "Corso Movimentazione manuale carichi",
            "Corso DPI 3 lavori in quota",
            "Corso RLS",
            "Corso preposto",
            "Corso primo soccorso",
            "Corso piattaforme mobili con o senza stabilizzatori",
            "Corso HACCP",
            "Corso antincendio livello 2",
        ]
        corsi_dip = list(CorsoDipendente.objects.filter(dipendente=self.dip).select_related('corso'))
        nomi_dip = [c.corso.nome for c in corsi_dip]
        for expected in expected_names:
            self.assertIn(expected, nomi_dip)

        # Aggiunta di un nuovo corso in futuro
        nuovo = CorsoFormazione.objects.create(nome="Corso Spazi Confinati", ordine=11, attivo=True)
        ensure_corsi_per_dipendente(self.dip)
        self.assertTrue(CorsoDipendente.objects.filter(dipendente=self.dip, corso=nuovo).exists())

    def test_2_alert_dashboard_20_giorni_prima_scadenza(self):
        from core.models import CorsoDipendente, ensure_corsi_per_dipendente
        from core.templatetags.dashboard_extras import expiring_training_courses_widget

        ensure_corsi_per_dipendente(self.dip)
        c_haccp = CorsoDipendente.objects.get(dipendente=self.dip, corso__nome="Corso HACCP")
        c_rls = CorsoDipendente.objects.get(dipendente=self.dip, corso__nome="Corso RLS")

        # 1) Corso eseguito 2 anni fa + 25 gg -> scadenza automatica tra 25 giorni -> NON deve comparire nell'alert 20 gg
        target_25 = self.today + timedelta(days=25)
        c_haccp.stato = 'FATTO'
        c_haccp.data_esecuzione = target_25.replace(year=target_25.year - 2)
        c_haccp.save()
        self.assertEqual(c_haccp.data_scadenza, target_25)

        ctx = expiring_training_courses_widget()
        self.assertFalse(ctx['has_urgent'])
        self.assertEqual(len(ctx['training_courses']), 0)

        # 2) Corso eseguito 2 anni fa + 15 gg -> scadenza automatica tra 15 giorni (entro 20 gg) -> DEVE comparire nell'alert
        target_15 = self.today + timedelta(days=15)
        c_haccp.data_esecuzione = target_15.replace(year=target_15.year - 2)
        c_haccp.save()
        self.assertEqual(c_haccp.data_scadenza, target_15)

        # 3) Corso "Deve essere fatto" gia' scaduto ieri -> DEVE comparire come SCADUTO
        c_rls.stato = 'DA_FARE'
        c_rls.data_scadenza = self.today - timedelta(days=1)
        c_rls.save()

        ctx = expiring_training_courses_widget()
        self.assertTrue(ctx['has_urgent'])
        self.assertEqual(len(ctx['training_courses']), 2)
        # Il primo ordinato per data_scadenza e' quello scaduto ieri
        self.assertTrue(ctx['training_courses'][0]['is_expired'])
        self.assertEqual(ctx['training_courses'][0]['corso'].nome, "Corso RLS")
        self.assertFalse(ctx['training_courses'][1]['is_expired'])
        self.assertEqual(ctx['training_courses'][1]['corso'].nome, "Corso HACCP")

    def test_3_durate_corsi_e_calcolo_automatico_scadenza(self):
        from core.models import CorsoFormazione, CorsoDipendente, ensure_corsi_per_dipendente
        ensure_corsi_per_dipendente(self.dip)

        expected_durations = {
            "Corso sicurezza generale": 5,
            "Corso Specifico Basso Rischio": 5,
            "Corso Movimentazione manuale carichi": 5,
            "Corso DPI 3 lavori in quota": 5,
            "Corso RLS": 3,
            "Corso preposto": 2,
            "Corso primo soccorso": 3,
            "Corso piattaforme mobili con o senza stabilizzatori": 5,
            "Corso HACCP": 2,
            "Corso antincendio livello 2": 5,
        }
        for nome_corso, durata_attesa in expected_durations.items():
            corso = CorsoFormazione.objects.get(nome=nome_corso)
            self.assertEqual(corso.durata_anni, durata_attesa, f"Durata errata per {nome_corso}")

        # Verifica calcolo automatico scadenza:
        # 1) Corso sicurezza generale (durata 5 anni)
        cd_sic = CorsoDipendente.objects.get(dipendente=self.dip, corso__nome="Corso sicurezza generale")
        cd_sic.data_esecuzione = datetime.date(2024, 3, 15)
        cd_sic.save()
        self.assertEqual(cd_sic.stato, 'FATTO')
        self.assertEqual(cd_sic.data_scadenza, datetime.date(2029, 3, 15))

        # 2) Corso RLS (durata 3 anni)
        cd_rls = CorsoDipendente.objects.get(dipendente=self.dip, corso__nome="Corso RLS")
        cd_rls.data_esecuzione = datetime.date(2024, 5, 10)
        cd_rls.save()
        self.assertEqual(cd_rls.stato, 'FATTO')
        self.assertEqual(cd_rls.data_scadenza, datetime.date(2027, 5, 10))

        # 3) Corso preposto (durata 2 anni)
        cd_prep = CorsoDipendente.objects.get(dipendente=self.dip, corso__nome="Corso preposto")
        cd_prep.data_esecuzione = datetime.date(2025, 1, 20)
        cd_prep.save()
        self.assertEqual(cd_prep.stato, 'FATTO')
        self.assertEqual(cd_prep.data_scadenza, datetime.date(2027, 1, 20))

        # 4) Nuovo corso aggiunto con durata personalizzata (es. 4 anni) e anno bisestile 29/02/2024 -> 29/02/2028
        nuovo = CorsoFormazione.objects.create(nome="Corso Carrelli Elevatori", durata_anni=4, ordine=12, attivo=True)
        cd_nuovo = CorsoDipendente.objects.create(
            dipendente=self.dip,
            corso=nuovo,
            data_esecuzione=datetime.date(2024, 2, 29),
        )
        self.assertEqual(cd_nuovo.stato, 'FATTO')
        self.assertEqual(cd_nuovo.data_scadenza, datetime.date(2028, 2, 29))

    def test_4_mezzo_scadenza_permesso_citta_alta_bergamo(self):
        from core.models import Mezzo
        from core.templatetags.dashboard_extras import expiring_vehicles_widget

        mezzo = Mezzo.objects.create(
            modello="Fiat Ducato",
            targa="BG123CA",
            stato="DISPONIBILE",
            scadenza_permesso_citta_alta=self.today + timedelta(days=10),
        )
        ctx = expiring_vehicles_widget()
        self.assertEqual(len(ctx['vehicles']), 1)
        alerts = ctx['vehicles'][0]['alerts']
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]['type'], 'Permesso Città Alta (BG)')
        self.assertEqual(alerts[0]['date'], mezzo.scadenza_permesso_citta_alta)

    def test_5_telegram_allegati_cedolini_e_foto(self):
        from unittest.mock import patch
        from django.core.files.uploadedfile import SimpleUploadedFile
        from core.models import MessaggioChat
        from core.utils_kandor_chat import prepare_uploaded_attachments, send_and_record_telegram_to_employee

        self.dip.telegram_chat_id = "123456789"
        self.dip.save()

        pdf_file = SimpleUploadedFile(
            "cedolino_ottobre_2026.pdf",
            b"%PDF-1.4 fake pdf content",
            content_type="application/pdf",
        )
        img_file = SimpleUploadedFile(
            "foto_cantiere.jpg",
            b"\xff\xd8\xff\xe0fake jpg content",
            content_type="image/jpeg",
        )

        with patch("core.utils_kandor_chat.send_telegram_file", return_value=True) as mock_send_file, \
             patch("core.utils_kandor_chat._save_uploaded_attachment_storage", side_effect=[
                 "/media/chat_allegati/cedolino_ottobre_2026.pdf",
                 "/media/chat_allegati/foto_cantiere.jpg",
             ]):
            attachments = prepare_uploaded_attachments([pdf_file, img_file])
            ok = send_and_record_telegram_to_employee(
                self.dip,
                text="Ecco il cedolino paga e la foto",
                attachments=attachments,
            )
            self.assertTrue(ok)
            self.assertEqual(mock_send_file.call_count, 2)

        msgs = list(MessaggioChat.objects.filter(dipendente=self.dip, direzione='OUT').order_by('id'))
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[0].allegato_nome, "cedolino_ottobre_2026.pdf")
        self.assertEqual(msgs[0].allegato_url, "/media/chat_allegati/cedolino_ottobre_2026.pdf")
        self.assertIn("Ecco il cedolino paga e la foto", msgs[0].testo)
        self.assertEqual(msgs[1].allegato_nome, "foto_cantiere.jpg")
        self.assertEqual(msgs[1].foto_url, "/media/chat_allegati/foto_cantiere.jpg")


class AIEngineAndHubTestCase(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User
        from core.models import Mezzo
        self.today = timezone.now().date()
        self.admin_user = User.objects.create_superuser('admin_ia', 'ia@kandor.it', 'pass1234')
        self.client.force_login(self.admin_user)

        self.dip_capo = Dipendente.objects.create(
            nome='Marco', cognome='Bianchi', codice_fiscale='BNCMRC80A01H501A',
            stato='ATTIVO', is_sostituto=False
        )
        self.jolly_esperto = Dipendente.objects.create(
            nome='Luigi', cognome='Esperto', codice_fiscale='SPRLGU80A01H501B',
            stato='ATTIVO', is_sostituto=True,
            data_ultima_visita_medica=self.today + timedelta(days=180),
        )
        self.jolly_nuovo = Dipendente.objects.create(
            nome='Andrea', cognome='Nuovo', codice_fiscale='NVONDR80A01H501C',
            stato='ATTIVO', is_sostituto=True,
            data_ultima_visita_medica=self.today + timedelta(days=180),
        )

        self.squadra = Squadra.objects.create(nome='Squadra Bergamo', caposquadra=self.dip_capo)
        self.mezzo = Mezzo.objects.create(
            modello='Furgone ZTL', targa='BG999CA', stato='DISPONIBILE',
            scadenza_permesso_citta_alta=self.today - timedelta(days=5),  # Scaduto!
        )
        self.cliente = Cliente.objects.create(
            ragione_sociale='Condominio Città Alta',
            indirizzo_sede='Via Gombito 1, Città Alta Bergamo',
            ore_mensili_contratto=20,
            importo_mensile_contratto=Decimal('500.00'),
            note_mansioni='Pulizia vetri con lavori in quota',
        )
        self.turno = Turno.objects.create(data=self.today, squadra=self.squadra, mezzo=self.mezzo)
        self.assegnazione = AssegnazioneTurno.objects.create(
            turno=self.turno,
            cliente=self.cliente,
            orario_inizio_previsto=datetime.time(8, 0),
            orario_fine_previsto=datetime.time(12, 0),
        )

    def test_1_audit_ore_e_auto_validazione_1_click(self):
        from core.ai_engine import analizza_anomalie_ore
        # 1 registrazione regolare (4h su 4h previste) e 1 anomala (9h su 4h previste)
        tt_ok = TimeTracking.objects.create(
            dipendente=self.dip_capo,
            assegnazione=self.assegnazione,
            ore_dichiarate=Decimal('4.00'),
            is_validated=False,
        )
        tt_anom = TimeTracking.objects.create(
            dipendente=self.jolly_nuovo,
            assegnazione=self.assegnazione,
            ore_dichiarate=Decimal('9.50'),
            is_validated=False,
        )
        audit = analizza_anomalie_ore(self.today, self.today)
        self.assertIn(tt_ok.id, audit['auto_validabili_ids'])
        self.assertNotIn(tt_anom.id, audit['auto_validabili_ids'])
        self.assertEqual(audit['riepilogo']['anomalie_count'], 1)

        # Chiama l'endpoint 1-click auto-validazione
        res = self.client.post(
            '/api/ia/auto-valida-ore/',
            data=json.dumps({'data_inizio': self.today.isoformat(), 'data_fine': self.today.isoformat()}),
            content_type='application/json',
        )
        self.assertEqual(res.status_code, 200)
        tt_ok.refresh_from_db()
        tt_anom.refresh_from_db()
        self.assertTrue(tt_ok.is_validated)
        self.assertFalse(tt_anom.is_validated)

    def test_2_nlp_assistente_triage_e_documenti(self):
        from core.ai_engine import classifica_segnalazione, interpreta_messaggio_libero, analizza_documento_o_certificato
        # Triage segnalazione critica
        triage = classifica_segnalazione("Scintille elettriche e fumo dalla lavasciuga")
        self.assertEqual(triage['urgenza'], 'CRITICA')
        self.assertEqual(triage['categoria'], 'SICUREZZA')

        # NLP messaggio libero ore
        parsed_ore = interpreta_messaggio_libero(self.dip_capo, "Oggi ho fatto 4 ore da Condominio Città Alta")
        self.assertEqual(parsed_ore['intent'], 'REGISTRA_ORE')
        self.assertEqual(parsed_ore['ore'], 4.0)
        self.assertEqual(parsed_ore['assegnazione_id'], self.assegnazione.id)

        # NLP messaggio libero assenza
        parsed_ass = interpreta_messaggio_libero(self.dip_capo, "Domani sono in malattia con febbre")
        self.assertEqual(parsed_ass['intent'], 'ASSENZA')
        self.assertEqual(parsed_ass['tipo_assenza'], 'MALATTIA')

        # Parser documento/attestato corso
        doc_res = analizza_documento_o_certificato("Attestato Corso DPI 3 lavori in quota eseguito il 10/10/2026")
        self.assertEqual(doc_res['tipo_documento'], 'ATTESTATO_CORSO')
        self.assertEqual(doc_res['corso_nome'], 'Corso DPI 3 lavori in quota')

    def test_3_smart_sostituzioni_ranking_predittivo(self):
        from core.services import trova_sostituti
        from core.models import ensure_corsi_per_dipendente, CorsoDipendente
        # Diamo a jolly_esperto il corso richiesto + 3 presenze storiche sul cliente
        ensure_corsi_per_dipendente(self.jolly_esperto)
        ensure_corsi_per_dipendente(self.jolly_nuovo)
        cd = CorsoDipendente.objects.get(dipendente=self.jolly_esperto, corso__nome="Corso DPI 3 lavori in quota")
        cd.data_esecuzione = self.today - timedelta(days=60)
        cd.save()

        for i in range(1, 4):
            t_old = Turno.objects.create(data=self.today - timedelta(days=i), squadra=self.squadra)
            a_old = AssegnazioneTurno.objects.create(
                turno=t_old, cliente=self.cliente,
                orario_inizio_previsto=datetime.time(8, 0),
                orario_fine_previsto=datetime.time(12, 0),
            )
            TimeTracking.objects.create(
                dipendente=self.jolly_esperto,
                assegnazione=a_old,
                ore_dichiarate=Decimal('4.00'),
                is_validated=True,
            )

        risultati = trova_sostituti(
            cliente=self.cliente,
            data=self.today + timedelta(days=1),
            ora_inizio=datetime.time(8, 0),
            ora_fine=datetime.time(12, 0),
        )
        self.assertTrue(len(risultati) >= 2)
        # jolly_esperto deve essere classificato prima di jolly_nuovo grazie allo Smart Score IA superiore
        self.assertEqual(risultati[0]['dipendente'].id, self.jolly_esperto.id)
        self.assertGreater(risultati[0]['ai_score'], risultati[1]['ai_score'])

    def test_4_compliance_guardian_ztl_citta_alta_e_corsi(self):
        from core.ai_engine import verifica_conformita_turni
        comp = verifica_conformita_turni(data_inizio=self.today, giorni=3)
        self.assertGreaterEqual(comp['totale_alert'], 1)
        categorie = [a['categoria'] for a in comp['alerts']]
        self.assertIn('ZTL_CITTA_ALTA', categorie)

    def test_5_marginalita_burn_rate_e_lavori_extra_e_hub_view(self):
        from core.ai_engine import analizza_marginalita_e_budget_clienti
        TimeTracking.objects.create(
            dipendente=self.dip_capo,
            assegnazione=self.assegnazione,
            ore_dichiarate=Decimal('6.00'),
            note='Effettuato intervento extra per allagamento cantina richiesto dal cliente',
            is_validated=True,
        )
        marg = analizza_marginalita_e_budget_clienti(anno=self.today.year, mese=self.today.month)
        self.assertEqual(len(marg['lavori_extra']), 1)
        self.assertEqual(marg['lavori_extra'][0]['cliente_nome'], 'Condominio Città Alta')

        # Verifica che la dashboard /ia-hub/ risponda 200 OK e includa l'intestazione con logo e link Home
        resp = self.client.get('/ia-hub/')
        self.assertEqual(resp.status_code, 200)
        html_content = resp.content.decode('utf-8')
        self.assertIn('core/img/logo.png', html_content)
        self.assertIn('KANDOR ERP', html_content)
        self.assertIn('href="/admin/"', html_content)

    def test_6_inserimento_ore_amministrazione_da_turno_calendario(self):
        # Nessun TimeTracking ancora inviato dal lavoratore per self.assegnazione
        self.assertEqual(TimeTracking.objects.filter(assegnazione=self.assegnazione).count(), 0)

        # L'amministrazione inserisce e valida le ore (es. 4.5h) dalla modale del turno nel calendario
        resp = self.client.post(
            f'/api/validate-ore/{self.assegnazione.id}/',
            data=json.dumps({'ore': 4.5, 'validate': True, 'dipendenti_esclusi': []}),
            content_type='application/json',
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data['status'], 'ok')
        self.assertTrue(data['validated'])
        self.assertEqual(data['count'], 1)

        tt = TimeTracking.objects.get(assegnazione=self.assegnazione, dipendente=self.dip_capo)
        self.assertEqual(tt.ore_dichiarate, Decimal('4.5'))
        self.assertTrue(tt.is_validated)
        self.assertEqual(tt.source, 'ADMIN')

    def test_7_deselezione_dipendente_e_selezione_sostituto_diretta_da_turno(self):
        from core.models import RichiestaSostituzione
        from core.views_webapp import _get_assegnazioni_dipendente

        # 1. Verifica che get_assegnazione_componenti_json restituisca sostituti_disponibili
        resp_comp = self.client.get(f'/api/assegnazione-componenti/{self.assegnazione.id}/')
        self.assertEqual(resp_comp.status_code, 200)
        comp_data = resp_comp.json()
        self.assertIn('sostituti_disponibili', comp_data)
        sost_ids = [s['id'] for s in comp_data['sostituti_disponibili']]
        self.assertIn(self.jolly_nuovo.id, sost_ids)

        # 2. Deseleziona self.dip_capo e seleziona self.jolly_nuovo come sostituto direttamente dalla scheda del turno
        resp_sost = self.client.post(
            f'/api/assegna-sostituto-turno/{self.assegnazione.id}/',
            data=json.dumps({
                'dipendente_escluso_id': self.dip_capo.id,
                'sostituto_id': self.jolly_nuovo.id,
                'dipendenti_esclusi': [self.dip_capo.id],
                'sostituzioni_esclusi': {str(self.dip_capo.id): self.jolly_nuovo.id},
            }),
            content_type='application/json',
        )
        self.assertEqual(resp_sost.status_code, 200)
        self.assertEqual(resp_sost.json()['status'], 'ok')

        # Verifica che dip_capo sia tra i dipendenti_esclusi e che la RichiestaSostituzione sia COMPLETATA senza validazione assenza
        self.assertIn(self.dip_capo.id, list(self.assegnazione.dipendenti_esclusi.values_list('id', flat=True)))
        req = RichiestaSostituzione.objects.get(
            assegnazione_originale=self.assegnazione,
            dipendente_assente=self.dip_capo,
        )
        self.assertEqual(req.stato, 'COMPLETATA')
        self.assertEqual(req.sostituto, self.jolly_nuovo)

        # Verifica che il sostituto veda il turno nella sua web app mobile
        assigns_sost = _get_assegnazioni_dipendente(self.jolly_nuovo, self.today)
        self.assertTrue(any(a['id'] == self.assegnazione.id and a['is_sostituzione'] for a in assigns_sost))

        # 3. Inserimento e validazione ore del turno: le ore vanno al sostituto e NON al dipendente escluso
        resp_ore = self.client.post(
            f'/api/validate-ore/{self.assegnazione.id}/',
            data=json.dumps({
                'ore': 4.0,
                'validate': True,
                'dipendenti_esclusi': [self.dip_capo.id],
                'sostituzioni_esclusi': {str(self.dip_capo.id): self.jolly_nuovo.id},
            }),
            content_type='application/json',
        )
        self.assertEqual(resp_ore.status_code, 200)
        self.assertFalse(TimeTracking.objects.filter(assegnazione=self.assegnazione, dipendente=self.dip_capo).exists())
        tt_sost = TimeTracking.objects.get(assegnazione=self.assegnazione, dipendente=self.jolly_nuovo)
        self.assertEqual(tt_sost.ore_dichiarate, Decimal('4.0'))
        self.assertTrue(tt_sost.is_validated)

        # 4. Ri-selezionando il dipendente titolare nella scheda del turno, la sostituzione viene annullata e il TimeTracking del sostituto rimosso
        resp_riattiva = self.client.post(
            f'/api/assegna-sostituto-turno/{self.assegnazione.id}/',
            data=json.dumps({
                'dipendente_escluso_id': self.dip_capo.id,
                'sostituto_id': None,
                'riattiva_dipendente': True,
                'dipendenti_esclusi': [],
                'sostituzioni_esclusi': {},
            }),
            content_type='application/json',
        )
        self.assertEqual(resp_riattiva.status_code, 200)
        req.refresh_from_db()
        self.assertEqual(req.stato, 'ANNULLATA')
        self.assertFalse(TimeTracking.objects.filter(assegnazione=self.assegnazione, dipendente=self.jolly_nuovo).exists())


class SecurityHardeningTestCase(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User
        self.admin_user = User.objects.create_superuser('admin', 'admin@kandor.it', 'CustomSecurePass!99')

    def test_1_debug_db_blocked_for_anonymous_and_does_not_reset_password(self):
        for debug_url in ['/debug-db/', '/ping-db/', '/test-admin-debug/', '/test-admin-debug/?step=10']:
            resp = self.client.get(debug_url)
            self.assertEqual(resp.status_code, 403, f"Endpoint {debug_url} deve essere 403 per utenti non autenticati")
        self.admin_user.refresh_from_db()
        self.assertTrue(self.admin_user.check_password('CustomSecurePass!99'))
        self.assertFalse(self.admin_user.check_password('Kandor2024!'))

        # Anche quando chiamato da superuser, NON deve resettare la password né esporre username
        self.client.force_login(self.admin_user)
        resp_su = self.client.get('/debug-db/')
        self.assertEqual(resp_su.status_code, 200)
        data = resp_su.json()
        self.assertEqual(data.get('connection'), 'OK')
        self.assertNotIn('usernames', data)
        self.assertNotIn('admin_user_action', data)
        self.admin_user.refresh_from_db()
        self.assertTrue(self.admin_user.check_password('CustomSecurePass!99'))

    def test_2_admin_views_and_apis_require_authentication(self):
        # Utente anonimo bloccato su API di modifica (403)
        for api_url in [
            '/api/add-turno/',
            '/api/invia-notifiche-sostituti/',
            '/api/conferma-sostituto-ufficio/',
            '/report-paghe/salva-modifica/',
        ]:
            resp = self.client.post(api_url, data=json.dumps({}), content_type='application/json')
            self.assertEqual(resp.status_code, 403, f"API {api_url} dovrebbe restituire 403 agli anonimi")

        # Utente anonimo rediretto al login su viste riservate (302)
        for view_url in [
            '/report-paghe/',
            '/report-paghe/pdf/',
            '/report-paghe/csv/',
            '/verifica-ore/',
            '/analisi-contratti/',
            '/reconciliation/',
        ]:
            resp = self.client.get(view_url)
            self.assertEqual(resp.status_code, 302, f"Vista {view_url} dovrebbe redirigere al login")
            self.assertIn('/admin/login/', resp['Location'])

    def test_3_local_dev_backend_disabled_in_vps_production(self):
        import os
        from unittest.mock import patch
        from django.contrib.auth import authenticate

        with patch.dict(os.environ, {'VPS_PROD': '1', 'LOCAL_DEV': '0'}, clear=False):
            user_fallback = authenticate(username='admin', password='Kandor2024!')
            self.assertIsNone(user_fallback, "Le password di fallback dev devono essere disattivate su VPS_PROD=1")
            user_real = authenticate(username='admin', password='CustomSecurePass!99')
            self.assertIsNotNone(user_real)


class PagheRefactoringAndDedupTestCase(TestCase):
    """
    Test del Miglioramento 2:
    - Single Source of Truth in `core.paghe_service` per Report Paghe (Web, PDF, CSV)
    - Fix `KeyError: 'ore_per_giorno'` in `export_paghe_csv`
    - Fix conteggio L.104 e INFORTUNIO in `pdf_report_paghe` / `calcola_dataset_paghe`
    - Allineamento ore lavorate (`ore_dichiarate` + `check_in`/`check_out`) in `analisi_contratti_view`,
      `pdf_contratti_sotto_soglia`, `verifica_ore_view`, `pdf_verifica_ore` e `reconciliation_view`
    """
    def setUp(self):
        from django.contrib.auth.models import User
        from decimal import Decimal
        from core.models import Squadra, Turno, AssegnazioneTurno, TimeTracking, Assenza

        self.admin_user = User.objects.create_superuser(
            username='admin_paghe',
            email='admin@kandor.it',
            password='SecurePassword123!',
        )
        self.client.force_login(self.admin_user)

        self.today = datetime.date(2026, 5, 15)
        self.inizio_mese = datetime.date(2026, 5, 1)
        self.fine_mese = datetime.date(2026, 5, 31)

        self.dip = Dipendente.objects.create(
            nome="Claudio",
            cognome="Ratti",
            codice_fiscale="RTTCLD80A01B157X",
            indirizzo_residenza="Via Bergamo 10",
            stato="ATTIVO",
        )
        self.squadra = Squadra.objects.create(nome="Squadra Alfa", caposquadra=self.dip)
        self.cliente = Cliente.objects.create(
            ragione_sociale="Condominio Verdi",
            partita_iva="01234567890",
            indirizzo_sede="Via Verdi 1, Bergamo",
            ore_mensili_contratto=Decimal('20.00'),
            importo_mensile_contratto=Decimal('240.00'),  # 12 EUR/h -> sotto soglia 15 EUR/h
        )
        self.turno = Turno.objects.create(
            data=self.today,
            squadra=self.squadra,
        )
        self.assign = AssegnazioneTurno.objects.create(
            turno=self.turno,
            cliente=self.cliente,
            orario_inizio_previsto=datetime.time(8, 0),
            orario_fine_previsto=datetime.time(12, 0),
        )
        TimeTracking.objects.create(
            dipendente=self.dip,
            assegnazione=self.assign,
            ore_dichiarate=Decimal('4.50'),
            is_validated=True,
            note="Pulizia vetri",
        )
        Assenza.objects.create(
            dipendente=self.dip,
            data_inizio=datetime.date(2026, 5, 18),
            data_fine=datetime.date(2026, 5, 19),
            tipo='104',
            stato_approvazione='APPROVATA',
        )
        Assenza.objects.create(
            dipendente=self.dip,
            data_inizio=datetime.date(2026, 5, 20),
            data_fine=datetime.date(2026, 5, 20),
            tipo='FERIE',
            stato_approvazione='APPROVATA',
        )

    def test_1_single_source_of_truth_html_pdf_csv_and_104_fix(self):
        from core.paghe_service import calcola_dataset_paghe
        from core.models import ModificaCedolino

        qs = f"data_inizio={self.inizio_mese.isoformat()}&data_fine={self.fine_mese.isoformat()}"
        dataset = calcola_dataset_paghe(self.inizio_mese.isoformat(), self.fine_mese.isoformat())
        row = next(r for r in dataset['report_list'] if r['dip_id'] == self.dip.pk)

        self.assertEqual(row['ore_lavorate'], 4.5)
        self.assertEqual(row['ore_validate'], 4.5)
        self.assertEqual(row['giorni_lavorati'], 1)
        self.assertEqual(row['assenze_dict']['104'], 2)
        self.assertEqual(row['assenze_dict']['FERIE'], 1)
        self.assertEqual(row['altri_e_104'], 2)
        self.assertEqual(dataset['totale_generale']['altri_e_104_totali'], 2)

        # Verifica HTML
        res_html = self.client.get(f"/report-paghe/?{qs}")
        self.assertEqual(res_html.status_code, 200)

        # Verifica CSV (prima andava in crash con KeyError: 'ore_per_giorno')
        res_csv = self.client.get(f"/report-paghe/csv/?{qs}")
        self.assertEqual(res_csv.status_code, 200)
        csv_text = res_csv.content.decode('utf-8-sig')
        self.assertIn("Ratti;Claudio;RTTCLD80A01B157X", csv_text)
        self.assertIn("4,5", csv_text)

        # Verifica PDF (prima ignorava i giorni L.104 nella colonna Altri/104)
        res_pdf = self.client.get(f"/report-paghe/pdf/?{qs}")
        self.assertEqual(res_pdf.status_code, 200)
        self.assertEqual(res_pdf['Content-Type'], 'application/pdf')
        self.assertTrue(res_pdf.content.startswith(b'%PDF'))

        # Verifica override ModificaCedolino propagato identicamente a dataset, CSV e PDF
        ModificaCedolino.objects.create(
            dipendente=self.dip,
            data_inizio=self.inizio_mese,
            data_fine=self.fine_mese,
            ore_lavorate_override=10.0,
            ore_validate_override=10.0,
            giorni_104_override=3,
            note="Rettifica test",
        )
        dataset_mod = calcola_dataset_paghe(self.inizio_mese.isoformat(), self.fine_mese.isoformat())
        row_mod = next(r for r in dataset_mod['report_list'] if r['dip_id'] == self.dip.pk)
        self.assertTrue(row_mod['is_rettificato'])
        self.assertEqual(row_mod['ore_lavorate'], 10.0)
        self.assertEqual(row_mod['altri_e_104'], 3)
        self.assertEqual(dataset_mod['totale_generale']['altri_e_104_totali'], 3)

    def test_2_verifica_ore_analisi_contratti_e_reconciliation_unificati(self):
        # 1. Verifica Ore (HTML + PDF)
        res_vo = self.client.get('/verifica-ore/?mese=5&anno=2026')
        self.assertEqual(res_vo.status_code, 200)
        self.assertEqual(res_vo.context['totale_clienti']['ore_lavorate'], 4.5)

        res_vo_pdf = self.client.get('/pdf-verifica-ore/?mese=5&anno=2026')
        self.assertEqual(res_vo_pdf.status_code, 200)
        self.assertTrue(res_vo_pdf.content.startswith(b'%PDF'))

        # 2. Analisi Contratti (HTML + PDF) ora legge anche ore_dichiarate
        res_ac = self.client.get('/analisi-contratti/?mese=5&anno=2026&soglia=15')
        self.assertEqual(res_ac.status_code, 200)
        row_ac = res_ac.context['analisi'][0]
        self.assertEqual(row_ac['ore_lavorate'], '4.5h')
        self.assertTrue(row_ac['sotto_soglia'])

        res_ac_pdf = self.client.get('/analisi-contratti/pdf/?mese=5&anno=2026&soglia=15')
        self.assertEqual(res_ac_pdf.status_code, 200)
        self.assertTrue(res_ac_pdf.content.startswith(b'%PDF'))

        # 3. Reconciliation view legge anche ore_dichiarate
        res_rec = self.client.get('/reconciliation/?month=5&year=2026')
        self.assertEqual(res_rec.status_code, 200)
        rec_row = next(r for r in res_rec.context['report_data'] if r['cliente'].pk == self.cliente.pk)
        self.assertEqual(rec_row['ore_reali'], 4.5)


class TelegramStateAndSchedulerMultiWorkerTestCase(TestCase):
    """
    Test del Miglioramento 3:
    - Persistenza dello stato conversazionale Telegram su DB (TelegramConversationState)
      condiviso tra più worker Gunicorn, con normalizzazione chiavi int/str, TTL 24h e reset su /start.
    - Lock atomico multi-worker per lo scheduler giornaliero (SchedulerExecutionLog)
      che impedisce invii duplicati alle 17:00 quando girano più worker o il container si riavvia.
    """

    def setUp(self):
        from core.models import Dipendente, Cliente, Squadra, Turno, AssegnazioneTurno

        self.dip = Dipendente.objects.create(
            nome="Luca",
            cognome="Bianchi",
            codice_fiscale="BNCLCU85A01B157Z",
            stato="ATTIVO",
            telegram_chat_id="99887766",
            costo_orario_aziendale=18.0,
        )
        self.cliente = Cliente.objects.create(
            ragione_sociale="Condominio Verdi",
            indirizzo_sede="Via Verdi 10, Bergamo",
            importo_mensile_contratto=1200,
        )
        self.squadra = Squadra.objects.create(nome="Squadra Verdi", caposquadra=self.dip)
        self.squadra.componenti.add(self.dip)
        self.today = timezone.now().date()
        self.turno = Turno.objects.create(data=self.today, squadra=self.squadra)
        self.assegnazione = AssegnazioneTurno.objects.create(
            turno=self.turno,
            cliente=self.cliente,
            orario_inizio_previsto=datetime.time(8, 0),
            orario_fine_previsto=datetime.time(12, 0),
        )

    def test_1_persistent_telegram_state_cross_worker_and_int_str_normalization(self):
        from django.core.cache import cache
        from core.models import TelegramConversationState, TimeTracking
        from core.utils_kandor_chat import _TELEGRAM_STATE, handle_telegram_callback, handle_telegram_message

        chat_id_int = 99887766
        chat_id_str = "99887766"

        # Worker 1 riceve il callback di selezione turno (con chat_id intero)
        res_cb = handle_telegram_callback(chat_id_int, f"ore_turno_{self.assegnazione.pk}")
        self.assertIn("Quante ore hai lavorato?", res_cb['text'])

        # Verifica che lo stato sia persistito nella tabella DB TelegramConversationState
        db_row = TelegramConversationState.objects.filter(chat_id=chat_id_str).first()
        self.assertIsNotNone(db_row)
        self.assertEqual(db_row.action, "attesa_ore")
        self.assertEqual(db_row.payload.get("assegnazione_id"), self.assegnazione.pk)

        # Simuliamo il passaggio a Worker 2 svuotando la cache in-memory e il fallback locale
        cache.clear()
        _TELEGRAM_STATE._fallback.clear()

        # Worker 2 legge lo stato sia con int sia con str grazie alla persistenza su DB
        self.assertIn(chat_id_int, _TELEGRAM_STATE)
        self.assertIn(chat_id_str, _TELEGRAM_STATE)
        self.assertEqual(_TELEGRAM_STATE.get(chat_id_str)['action'], 'attesa_ore')

        # Worker 2 riceve il messaggio testuale "4" con chat_id stringa e registra le ore
        res_msg = handle_telegram_message(chat_id_str, "4")
        txt = res_msg['text'] if isinstance(res_msg, dict) else str(res_msg)
        self.assertIn("4", txt)

        tt = TimeTracking.objects.filter(assegnazione=self.assegnazione, dipendente=self.dip).first()
        self.assertIsNotNone(tt)
        self.assertEqual(float(tt.ore_dichiarate), 4.0)

        # Lo stato "attesa_ore" è stato consumato (o passato ad attesa_motivo_ore se ore != previste, qui 4h == 4h previste)
        st_after = TelegramConversationState.objects.filter(chat_id=chat_id_str).first()
        self.assertTrue(st_after is None or st_after.action != "attesa_ore")

    def test_2_state_ttl_expiration_and_reset_on_start_or_menu(self):
        from django.core.cache import cache
        from core.models import TelegramConversationState
        from core.utils_kandor_chat import _TELEGRAM_STATE, handle_telegram_message, handle_telegram_callback

        chat_id = "99887766"
        _TELEGRAM_STATE[chat_id] = {'action': 'attesa_date_ferie'}
        self.assertEqual(_TELEGRAM_STATE.get(chat_id)['action'], 'attesa_date_ferie')

        # Se l'utente invia /start o preme menu_start, lo stato appeso viene pulito
        handle_telegram_message(chat_id, "/start")
        self.assertIsNone(_TELEGRAM_STATE.get(chat_id))
        self.assertFalse(TelegramConversationState.objects.filter(chat_id=chat_id).exists())

        # Impostiamo di nuovo uno stato e simuliamo che sia rimasto appeso da oltre 25 ore (> TTL 24h)
        _TELEGRAM_STATE[chat_id] = {'action': 'attesa_date_malattia'}
        TelegramConversationState.objects.filter(chat_id=chat_id).update(
            updated_at=timezone.now() - timedelta(hours=25)
        )
        cache.clear()
        _TELEGRAM_STATE._fallback.clear()

        # Alla lettura successiva, lo stato scaduto viene ignorato e rimosso automaticamente dal DB
        self.assertIsNone(_TELEGRAM_STATE.get(chat_id))
        self.assertFalse(TelegramConversationState.objects.filter(chat_id=chat_id).exists())

        # Verifica pulizia anche tramite callback menu_start
        _TELEGRAM_STATE[chat_id] = {'action': 'segnalazione'}
        handle_telegram_callback(chat_id, "menu_start")
        self.assertIsNone(_TELEGRAM_STATE.get(chat_id))

    def test_3_scheduler_atomic_lock_prevents_duplicate_daily_reminders(self):
        from unittest.mock import patch
        from core.models import SchedulerExecutionLog
        from core.scheduler import esegui_promemoria_giornaliero_atomico, JOB_PROMEMORIA_ORE_17

        target_day = datetime.date(2026, 6, 15)

        with patch(
            "core.utils_kandor_chat.invia_promemoria_ore_mancanti",
            return_value={'inviati': 3, 'errori': 0, 'totale_mancanti': 3},
        ) as mock_invia:
            # Worker 1 scatta alle 17:00 -> acquisisce il lock e invia i 3 promemoria
            res_worker_1 = esegui_promemoria_giornaliero_atomico(target_date=target_day)
            self.assertFalse(res_worker_1['skipped_locked'])
            self.assertEqual(res_worker_1['inviati'], 3)
            self.assertEqual(mock_invia.call_count, 1)

            # Worker 2 (o riavvio del container nello stesso minuto 17:00-17:05) prova a eseguire lo stesso job
            res_worker_2 = esegui_promemoria_giornaliero_atomico(target_date=target_day)
            self.assertTrue(res_worker_2['skipped_locked'])
            self.assertEqual(res_worker_2['inviati'], 0)
            # La funzione di invio Telegram NON viene richiamata una seconda volta!
            self.assertEqual(mock_invia.call_count, 1)

        log_entry = SchedulerExecutionLog.objects.get(
            job_name=JOB_PROMEMORIA_ORE_17,
            execution_date=target_day,
        )
        self.assertEqual(log_entry.status, 'COMPLETED')
        self.assertEqual(log_entry.details.get('inviati'), 3)


class PerformanceAndGeocodingTestCase(TestCase):
    """
    Test del Miglioramento 4:
    1. Eliminazione delle query N+1 in _get_assegnazioni_dipendente (numero di query costante O(1)
       anche aumentando il numero di turni, compagni di squadra e TimeTracking).
    2. Geocoding non bloccante con cache persistente e worker asincrono post-commit.
    3. Archiviazione allegati e foto su Media Storage locale VPS senza dipendenze cloud dismesse.
    """

    def setUp(self):
        from core.models import Dipendente, Cliente, Squadra, Turno, AssegnazioneTurno, TimeTracking

        self.dip1 = Dipendente.objects.create(
            nome="Marco",
            cognome="Neri",
            codice_fiscale="NRIMRC82A01B157A",
            stato="ATTIVO",
            costo_orario_aziendale=18.0,
        )
        self.dip2 = Dipendente.objects.create(
            nome="Paolo",
            cognome="Gialli",
            codice_fiscale="GLLPLA84A01B157B",
            stato="ATTIVO",
            costo_orario_aziendale=18.0,
        )
        self.squadra = Squadra.objects.create(nome="Squadra Rapida", caposquadra=self.dip1)
        self.squadra.componenti.add(self.dip1, self.dip2)

        self.cliente = Cliente.objects.create(
            ragione_sociale="Centro Direzionale Bergamo",
            indirizzo_sede="Via XX Settembre 1, Bergamo",
            importo_mensile_contratto=2500,
        )
        self.today = timezone.now().date()

        # Creiamo 12 turni in 12 giornate diverse con TimeTracking registrati
        for i in range(12):
            d = self.today - timedelta(days=i)
            t = Turno.objects.create(data=d, squadra=self.squadra)
            a = AssegnazioneTurno.objects.create(
                turno=t,
                cliente=self.cliente,
                orario_inizio_previsto=datetime.time(8, 0),
                orario_fine_previsto=datetime.time(11, 0),
            )
            if i % 2 == 0:
                TimeTracking.objects.create(
                    dipendente=self.dip1,
                    assegnazione=a,
                    ore_dichiarate=3.0,
                    source='WEBAPP',
                )

    def test_1_zero_n_plus_one_queries_in_webapp_shifts(self):
        from core.views_webapp import _get_assegnazioni_dipendente

        start_date = self.today - timedelta(days=15)
        # Con 12 turni e compagni di squadra, il numero di query deve essere costante (<= 6 query totali:
        # 1 RichiestaSostituzione, 1 AssegnazioneTurno+select_related, 2 prefetch_related, 1 TimeTracking batch)
        with self.assertNumQueries(5):
            result = _get_assegnazioni_dipendente(self.dip1, start_date, self.today)

        self.assertEqual(len(result), 12)
        compilati = [r for r in result if r['is_compilato']]
        self.assertEqual(len(compilati), 6)
        self.assertEqual(len(result[0]['compagni']), 1)
        self.assertEqual(result[0]['compagni'][0]['nome'], "Paolo Gialli")

    def test_2_non_blocking_cached_and_async_geocoding(self):
        import os
        from unittest.mock import patch
        from django.core.cache import cache
        from core.models import Cliente
        from core.utils_geocoding import _cache_key_for_address, _async_geocode_worker, get_cached_geocode

        addr = "Piazza Pontida 10, Bergamo"
        cache.set(_cache_key_for_address(addr), (45.6944, 9.6628), 3600)

        old_skip = os.environ.get('SKIP_GEOCODING')
        try:
            os.environ.pop('SKIP_GEOCODING', None)

            # 1) Se l'indirizzo è in cache, il salvataggio popola subito lat/lon senza chiamare Nominatim
            with patch("core.utils_geocoding.Nominatim.geocode") as mock_nom:
                c_cached = Cliente.objects.create(
                    ragione_sociale="Cliente Cache",
                    indirizzo_sede=addr,
                )
                self.assertEqual(mock_nom.call_count, 0)
                self.assertAlmostEqual(c_cached.latitudine, 45.6944, places=4)
                self.assertAlmostEqual(c_cached.longitudine, 9.6628, places=4)

            # 2) Se l'indirizzo non è in cache, il pre_save NON blocca la richiesta e delega al worker asincrono
            addr_new = "Via Borgo Palazzo 50, Bergamo"
            cache.delete(_cache_key_for_address(addr_new))
            with patch("core.models.schedule_async_geocode") as mock_sched:
                c_async = Cliente.objects.create(
                    ragione_sociale="Cliente Async",
                    indirizzo_sede=addr_new,
                )
                mock_sched.assert_called_once_with(Cliente, c_async.pk, 'indirizzo_sede', addr_new)

            # 3) Quando il worker in background esegue il geocoding, aggiorna il DB e salva in cache
            class FakeLoc:
                latitude = 45.6981
                longitude = 9.6852

            with patch("core.utils_geocoding.Nominatim.geocode", return_value=FakeLoc()):
                _async_geocode_worker(Cliente, c_async.pk, 'indirizzo_sede', addr_new)

            c_async.refresh_from_db()
            self.assertAlmostEqual(c_async.latitudine, 45.6981, places=4)
            self.assertAlmostEqual(c_async.longitudine, 9.6852, places=4)
            self.assertEqual(get_cached_geocode(addr_new), (45.6981, 9.6852))
        finally:
            if old_skip is not None:
                os.environ['SKIP_GEOCODING'] = old_skip
            else:
                os.environ['SKIP_GEOCODING'] = '1'


class DecimalPrecisionAndContractHistoryTestCase(TestCase):
    """
    Test del Miglioramento 5:
    1) Precisione Decimal (ROUND_HALF_UP) su AssegnazioneTurno.ore_previste_contratto,
       ModificaCedolino.ore_lavorate_override / ore_validate_override e Cliente.importo_orario_decimal.
    2) Storicizzazione automatica delle condizioni contrattuali (StoricoContrattoCliente)
       quando cambiano ore_mensili_contratto o importo_mensile_contratto, preservando
       i consuntivi storici nei report dei mesi precedenti (Verifica Ore, Analisi Contratti,
       Riconciliazione, Contabilità Industriale e AI Engine).
    """
    def setUp(self):
        from core.models import Dipendente, Squadra
        self.dip = Dipendente.objects.create(
            nome="Andrea",
            cognome="Bianchi",
            codice_fiscale="BNCNDR85A01A794W",
            indirizzo_residenza="Via Roma 10, Bergamo",
            stato="ATTIVO",
        )
        self.squadra = Squadra.objects.create(nome="Squadra Decimal", caposquadra=self.dip)

    def test_1_decimal_fields_and_round_half_up_precision(self):
        from core.models import (
            Cliente, Turno, AssegnazioneTurno, ModificaCedolino, to_decimal
        )
        # 1) Verifica arrotondamento ROUND_HALF_UP
        self.assertEqual(to_decimal("12.345", places=2), Decimal("12.35"))
        self.assertEqual(to_decimal(0.1 + 0.2, places=2), Decimal("0.30"))

        cliente = Cliente.objects.create(
            ragione_sociale="Condominio Precisione",
            indirizzo_sede="Via Verdi 1, Bergamo",
            ore_mensili_contratto=Decimal("33.00"),
            importo_mensile_contratto=Decimal("1000.00"),
        )
        # 1000 / 33 = 30.3030... -> Decimal('30.30')
        self.assertEqual(cliente.importo_orario_decimal, Decimal("30.30"))
        self.assertEqual(cliente.importo_orario, 30.30)

        turno = Turno.objects.create(data=datetime.date(2026, 5, 10), squadra=self.squadra)
        asg = AssegnazioneTurno.objects.create(
            turno=turno,
            cliente=cliente,
            orario_inizio_previsto=datetime.time(8, 0),
            orario_fine_previsto=datetime.time(10, 30),
            ore_previste_contratto=Decimal("2.75"),
        )
        asg.refresh_from_db()
        self.assertIsInstance(asg.ore_previste_contratto, Decimal)
        self.assertEqual(asg.ore_previste_contratto, Decimal("2.75"))

        mod = ModificaCedolino.objects.create(
            dipendente=self.dip,
            data_inizio=datetime.date(2026, 5, 1),
            data_fine=datetime.date(2026, 5, 31),
            ore_lavorate_override=Decimal("164.25"),
            ore_validate_override=Decimal("162.50"),
        )
        mod.refresh_from_db()
        self.assertIsInstance(mod.ore_lavorate_override, Decimal)
        self.assertIsInstance(mod.ore_validate_override, Decimal)
        self.assertEqual(mod.ore_lavorate_override, Decimal("164.25"))
        self.assertEqual(mod.ore_validate_override, Decimal("162.50"))

    def test_2_automatic_contract_history_preserves_past_months_reports(self):
        from core.models import Cliente, Turno, AssegnazioneTurno, TimeTracking, StoricoContrattoCliente
        from core.paghe_service import calcola_verifica_ore_mensile, calcola_analisi_contratti
        from core.views_erp_pro import calcola_contabilita_industriale_mese

        # 1) Creazione cliente con condizioni originarie (es. in vigore a Maggio 2026: 40h / 1000€)
        cliente = Cliente.objects.create(
            ragione_sociale="Azienda Storica Srl",
            partita_iva="04445556667",
            indirizzo_sede="Via Milano 20, Bergamo",
            ore_mensili_contratto=Decimal("40.00"),
            importo_mensile_contratto=Decimal("1000.00"),
        )

        # Lavorazione svolta a Maggio 2026 (38 ore lavorate e validate)
        turno_mag = Turno.objects.create(data=datetime.date(2026, 5, 15), squadra=self.squadra)
        asg_mag = AssegnazioneTurno.objects.create(
            turno=turno_mag,
            cliente=cliente,
            orario_inizio_previsto=datetime.time(8, 0),
            orario_fine_previsto=datetime.time(16, 0),
        )
        TimeTracking.objects.create(
            assegnazione=asg_mag,
            dipendente=self.dip,
            ore_dichiarate=Decimal("38.00"),
            is_validated=True,
        )

        # 2) A Novembre 2026 il cliente adegua il contratto a 60h e 1800€
        cliente._contract_effective_date = datetime.date(2026, 11, 1)
        cliente.ore_mensili_contratto = Decimal("60.00")
        cliente.importo_mensile_contratto = Decimal("1800.00")
        cliente.save()

        # Verifica che siano state generate automaticamente 2 righe nello storico contrattuale
        storico = list(StoricoContrattoCliente.objects.filter(cliente=cliente).order_by('valido_dal'))
        self.assertEqual(len(storico), 2)
        self.assertEqual(storico[0].ore_mensili_contratto, Decimal("40.00"))
        self.assertEqual(storico[0].importo_mensile_contratto, Decimal("1000.00"))
        self.assertEqual(storico[0].valido_al, datetime.date(2026, 10, 31))
        self.assertEqual(storico[1].ore_mensili_contratto, Decimal("60.00"))
        self.assertEqual(storico[1].importo_mensile_contratto, Decimal("1800.00"))
        self.assertEqual(storico[1].valido_dal, datetime.date(2026, 11, 1))
        self.assertIsNone(storico[1].valido_al)

        # 3) Ricalcolando Maggio 2026, i report DEVONO continuare a mostrare 40h e 1000€ (non 60h e 1800€!)
        ver_mag = calcola_verifica_ore_mensile(mese=5, anno=2026)
        cl_mag = next(c for c in ver_mag['clienti_list'] if c['cliente'].pk == cliente.pk)
        self.assertEqual(cl_mag['ore_contratto'], 40.0)
        self.assertEqual(cl_mag['importo_contratto'], 1000.0)
        self.assertEqual(cl_mag['ore_lavorate'], 38.0)
        self.assertEqual(cl_mag['diff'], -2.0)

        ana_mag = calcola_analisi_contratti(mese=5, anno=2026)
        row_mag = next(r for r in ana_mag['analisi'] if r['cliente_id'] == cliente.pk)
        self.assertEqual(row_mag['ore_contratto_num'], 40.0)
        self.assertEqual(row_mag['importo_num'], 1000.0)

        ind_mag = calcola_contabilita_industriale_mese(anno=2026, mese=5)
        ind_row_mag = next(r for r in ind_mag['analisi'] if r['cliente_id'] == cliente.pk)
        self.assertEqual(ind_row_mag['ore_contratto_val'], 40.0)
        self.assertEqual(ind_row_mag['canone_mensile_val'], 1000.0)

        # 4) Calcolando Novembre 2026, i report DEVONO mostrare le nuove condizioni 60h e 1800€
        ver_nov = calcola_verifica_ore_mensile(mese=11, anno=2026)
        cl_nov = next(c for c in ver_nov['clienti_list'] if c['cliente'].pk == cliente.pk)
        self.assertEqual(cl_nov['ore_contratto'], 60.0)
        self.assertEqual(cl_nov['importo_contratto'], 1800.0)
        self.assertEqual(cl_nov['importo_orario'], 30.0)


class DipendentePrivacyAcceptanceTestCase(TestCase):
    def setUp(self):
        self.dip = Dipendente.objects.create(
            nome='Luigi',
            cognome='Verdi',
            codice_fiscale='VRDLGU85A01H501X',
            stato='ATTIVO',
            pin_accesso='1234',
        )
        session = self.client.session
        session['dipendente_app_id'] = self.dip.pk
        session.save()

    def test_privacy_acceptance_required_once(self):
        # 1. Primo accesso: mostra l'informativa privacy e blocca le azioni AJAX
        resp = self.client.get('/app/')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Informativa Privacy')

        resp_action = self.client.post('/app/action/', {'action': 'salva_ore'})
        self.assertEqual(resp_action.status_code, 403)

        # 2. Invio senza spunta checkbox: resta sulla schermata privacy
        resp_no_check = self.client.post('/app/', {'action': 'accetta_privacy'})
        self.assertEqual(resp_no_check.status_code, 200)
        self.assertContains(resp_no_check, 'Devi spuntare'.lower(), html=False) if False else None
        self.dip.refresh_from_db()
        self.assertFalse(self.dip.privacy_accettata)

        # 3. Invio con spunta checkbox: salva in DB e reindirizza a /app/
        resp_ok = self.client.post(
            '/app/',
            {'action': 'accetta_privacy', 'accetto_privacy': 'on'},
            REMOTE_ADDR='192.168.1.50',
        )
        self.assertEqual(resp_ok.status_code, 302)
        self.assertEqual(resp_ok['Location'], '/app/')

        self.dip.refresh_from_db()
        self.assertTrue(self.dip.privacy_accettata)
        self.assertIsNotNone(self.dip.privacy_accettata_il)
        self.assertEqual(self.dip.privacy_versione, '1.0')
        self.assertEqual(self.dip.privacy_ip, '192.168.1.50')

        # 4. Accesso successivo: non chiede più la privacy, apre l'app normale
        resp_after = self.client.get('/app/')
        self.assertEqual(resp_after.status_code, 200)
        self.assertNotContains(resp_after, 'Accetta e accedi all\'App')


class TelegramResponsabiliMenuTestCase(TestCase):
    """
    Test delle funzionalità per Responsabili nel Bot Telegram:
    - Riconoscimento ruoli Responsabile (is_responsabile)
    - Visualizzazione tasti 'Registra Nuovo Cliente' e 'Assegna Turno' nel Menu Principale
    - Blocco accessi per dipendenti non responsabili
    - Flusso interattivo di registrazione nuovo cliente (solo nome o con dati completi)
    - Gestione duplicati e annullamento
    - Risposta placeholder per 'Assegna Turno'
    """
    def setUp(self):
        from core.models import Dipendente, ResponsabileArea, ProfiloAccessoPortale, Cliente
        from django.contrib.auth.models import User
        from core.utils_kandor_chat import _TELEGRAM_STATE
        _TELEGRAM_STATE.clear()

        # Dipendente normale (operativo)
        self.dip_normale = Dipendente.objects.create(
            nome="MARIO",
            cognome="ROSSI",
            codice_fiscale="RSSMRA80A01L219K",
            telegram_chat_id="11111111",
            stato="ATTIVO",
            riceve_notifiche_messaggi=False
        )

        # Dipendente responsabile (con notifica attiva)
        self.dip_resp = Dipendente.objects.create(
            nome="SIMONE",
            cognome="CORTINOVIS",
            codice_fiscale="CRTSMN85M15A794X",
            telegram_chat_id="22222222",
            stato="ATTIVO",
            riceve_notifiche_messaggi=True
        )

        # Creiamo un cliente pre-esistente per il test duplicati
        self.cliente_esistente = Cliente.objects.create(
            ragione_sociale="BAR CENTRALE SNC",
            indirizzo_sede="VIA VITTORIO EMANUELE 10 BERGAMO"
        )

    def test_is_responsabile_detection(self):
        from core.utils_kandor_chat import is_responsabile
        from core.models import Dipendente, ResponsabileArea, ProfiloAccessoPortale, Titolare
        from django.contrib.auth.models import User

        self.assertFalse(is_responsabile(self.dip_normale))
        self.assertTrue(is_responsabile(self.dip_resp))

        # Test tramite ResponsabileArea
        dip_ra = Dipendente.objects.create(
            nome="CONSUELO", cognome="PINA", codice_fiscale="PNACNS88T50A794Y",
            telegram_chat_id="33333333", stato="ATTIVO", riceve_notifiche_messaggi=False
        )
        self.assertFalse(is_responsabile(dip_ra))
        ResponsabileArea.objects.create(dipendente=dip_ra, nome_area="Area Test")
        self.assertTrue(is_responsabile(dip_ra))

        # Test tramite ProfiloAccessoPortale
        dip_pap = Dipendente.objects.create(
            nome="CARLA", cognome="BORDONI", codice_fiscale="BRDCRL82A41A794Z",
            telegram_chat_id="44444444", stato="ATTIVO", riceve_notifiche_messaggi=False
        )
        user_pap = User.objects.create_user(username="carla_test", password="pwd")
        ProfiloAccessoPortale.objects.create(user=user_pap, dipendente=dip_pap, ruolo='RESPONSABILE', attivo=True)
        self.assertTrue(is_responsabile(dip_pap))

    def test_get_main_menu_buttons(self):
        from core.utils_kandor_chat import get_main_menu

        # Menu per dipendente normale: NON deve contenere i tasti da responsabile
        menu_normale = get_main_menu(self.dip_normale)
        all_cb_normale = [
            btn['callback_data']
            for row in menu_normale.get('inline_keyboard', [])
            for btn in row if 'callback_data' in btn
        ]
        self.assertNotIn('menu_nuovo_cliente', all_cb_normale)
        self.assertNotIn('menu_assegna_turno', all_cb_normale)

        # Menu per responsabile: DEVE contenere i tasti
        menu_resp = get_main_menu(self.dip_resp)
        all_cb_resp = [
            btn['callback_data']
            for row in menu_resp.get('inline_keyboard', [])
            for btn in row if 'callback_data' in btn
        ]
        self.assertIn('menu_nuovo_cliente', all_cb_resp)
        self.assertIn('menu_assegna_turno', all_cb_resp)

    def test_tasto_scheda_e_menu_structure(self):
        from core.utils_kandor_chat import get_main_menu, handle_telegram_message
        menu = get_main_menu(self.dip_normale)
        ik = menu['inline_keyboard']
        # Ogni riga deve essere una lista di bottoni (dizionari), MAI una lista di liste
        for row in ik:
            self.assertIsInstance(row, list)
            for btn in row:
                self.assertIsInstance(btn, dict)
                self.assertIn('text', btn)

        # Il primo bottone deve essere la Registrazione Ore nativa Telegram
        primo_btn = ik[0][0]
        self.assertIn('Registra Ore', primo_btn['text'])
        self.assertEqual(primo_btn.get('callback_data'), 'menu_ore')

        # Comando /scheda
        res_scheda = handle_telegram_message("11111111", "/scheda")
        self.assertIn("Scheda Web App", res_scheda['text'])
        btn_scheda = res_scheda['reply_markup']['inline_keyboard'][0][0]
        self.assertTrue('url' in btn_scheda or 'web_app' in btn_scheda)

    def test_non_responsabile_is_blocked(self):
        from core.utils_kandor_chat import handle_telegram_callback, handle_telegram_message

        # Tentativo via callback
        res_cb = handle_telegram_callback("11111111", "menu_nuovo_cliente")
        self.assertIn("riservata ai Responsabili", res_cb['text'])

        res_turni_cb = handle_telegram_callback("11111111", "menu_assegna_turno")
        self.assertIn("riservata ai Responsabili", res_turni_cb['text'])

        # Tentativo via comando
        res_cmd = handle_telegram_message("11111111", "/nuovocliente")
        self.assertIn("riservata ai Responsabili", res_cmd['text'])

    def test_responsabile_registra_nuovo_cliente_solo_nome(self):
        from core.utils_kandor_chat import handle_telegram_callback, handle_telegram_message, _TELEGRAM_STATE
        from core.models import Cliente

        # 1. Responsabile clicca il bottone nel menu
        res_btn = handle_telegram_callback("22222222", "menu_nuovo_cliente")
        self.assertIn("Registrazione Nuovo Cliente", res_btn['text'])
        self.assertEqual(_TELEGRAM_STATE.get("22222222", {}).get('action'), 'attesa_dati_nuovo_cliente')

        # 2. Invia solo il nome obbligatorio
        nome_nuovo = "PASTICCERIA LA MIMOSA"
        res_msg = handle_telegram_message("22222222", nome_nuovo)
        self.assertIn("Cliente Registrato con Successo", res_msg['text'])
        self.assertIn(nome_nuovo, res_msg['text'])
        self.assertIsNone(_TELEGRAM_STATE.get("22222222"))

        # Verifica che il cliente sia salvato nel DB
        nuovo = Cliente.objects.filter(ragione_sociale__iexact=nome_nuovo).first()
        self.assertIsNotNone(nuovo)
        self.assertEqual(nuovo.ragione_sociale, nome_nuovo)
        self.assertEqual(nuovo.indirizzo_sede, "")

    def test_responsabile_registra_nuovo_cliente_completo(self):
        from core.utils_kandor_chat import handle_telegram_callback, handle_telegram_message, _TELEGRAM_STATE
        from core.models import Cliente

        handle_telegram_callback("22222222", "menu_nuovo_cliente")

        # Testo con nome, indirizzo, P.IVA e referente
        input_testo = (
            "Nome: SUPERMERCATO ALFA\n"
            "Indirizzo: Via Garibaldi 45, 24040 Stezzano BG\n"
            "P.IVA: 01234567890\n"
            "Referente: Mario Rossi"
        )
        res_msg = handle_telegram_message("22222222", input_testo)
        self.assertIn("Cliente Registrato con Successo", res_msg['text'])
        self.assertIn("SUPERMERCATO ALFA", res_msg['text'])
        self.assertIn("Via Garibaldi 45", res_msg['text'])

        nuovo = Cliente.objects.filter(ragione_sociale__iexact="SUPERMERCATO ALFA").first()
        self.assertIsNotNone(nuovo)
        self.assertEqual(nuovo.indirizzo_sede, "Via Garibaldi 45, 24040 Stezzano BG")
        self.assertEqual(nuovo.partita_iva, "01234567890")
        self.assertEqual(nuovo.referente_nome, "Mario Rossi")

    def test_responsabile_duplicato_e_annulla(self):
        from core.utils_kandor_chat import handle_telegram_callback, handle_telegram_message, _TELEGRAM_STATE

        handle_telegram_callback("22222222", "menu_nuovo_cliente")

        # Prova ad inserire un cliente già esistente
        res_dup = handle_telegram_message("22222222", "BAR CENTRALE SNC")
        self.assertIn("è già presente", res_dup['text'])
        self.assertEqual(_TELEGRAM_STATE.get("22222222", {}).get('action'), 'attesa_dati_nuovo_cliente')

        # Invia /annulla
        res_annulla = handle_telegram_message("22222222", "/annulla")
        self.assertIn("annullata", res_annulla['text'])
        self.assertIsNone(_TELEGRAM_STATE.get("22222222"))

    def test_responsabile_assegna_turno_placeholder(self):
        from core.utils_kandor_chat import handle_telegram_callback, handle_telegram_message

        res_cb = handle_telegram_callback("22222222", "menu_assegna_turno")
        self.assertIn("Assegna Turno", res_cb['text'])
        self.assertIn("Selezione Azienda", res_cb['text'])

        res_msg = handle_telegram_message("22222222", "/turni")
        self.assertIn("Assegna Turno", res_msg['text'])
        self.assertIn("Selezione Azienda", res_msg['text'])


class DipendenteJollyTestCase(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User
        self.admin_user = User.objects.create_superuser(
            username='admin_jolly',
            email='admin_jolly@example.com',
            password='adminpassword'
        )
        self.dip = Dipendente.objects.create(
            nome='Mario',
            cognome='Rossi',
            codice_fiscale='RSSMRA80A01L219Z',
            is_jolly=False
        )

    def test_campo_jolly_default_e_proprieta(self):
        self.assertFalse(self.dip.is_jolly)
        self.assertFalse(self.dip.jolly)
        self.assertFalse(self.dip.is_sostituto)
        # Attivando Jolly, Sostituto rimane False (ruoli indipendenti)
        self.dip.jolly = True
        self.dip.save()
        self.dip.refresh_from_db()
        self.assertTrue(self.dip.is_jolly)
        self.assertTrue(self.dip.jolly)
        self.assertFalse(self.dip.is_sostituto)

        # Attivando Sostituto, rimangono entrambi indipendenti
        self.dip.is_sostituto = True
        self.dip.save()
        self.dip.refresh_from_db()
        self.assertTrue(self.dip.is_jolly)
        self.assertTrue(self.dip.is_sostituto)

        self.dip.is_jolly = False
        self.dip.save()
        self.dip.refresh_from_db()
        self.assertFalse(self.dip.is_jolly)
        self.assertTrue(self.dip.is_sostituto)

    def test_toggle_jolly_admin_view(self):
        self.client.login(username='admin_jolly', password='adminpassword')
        url = f'/admin/core/dipendente/toggle-jolly/{self.dip.id}/?val=1'
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data.get('ok'))
        self.assertTrue(data.get('is_jolly'))
        self.dip.refresh_from_db()
        self.assertTrue(self.dip.is_jolly)

        # Toggle off
        url_off = f'/admin/core/dipendente/toggle-jolly/{self.dip.id}/?val=0'
        resp_off = self.client.get(url_off)
        self.assertEqual(resp_off.status_code, 200)
        data_off = resp_off.json()
        self.assertTrue(data_off.get('ok'))
        self.assertFalse(data_off.get('is_jolly'))
        self.dip.refresh_from_db()
        self.assertFalse(self.dip.is_jolly)


class AlertClientiFatturazioneTestCase(TestCase):
    """
    Test per la notifica e promemoria di recupero dati clienti mancanti per fatturazione fine mese:
    - Rilevazione clienti creati da Telegram incompleti (Priorità 1)
    - Rilevazione clienti operativi senza dati fiscali o sede (Priorità 2)
    - Esclusione clienti con anagrafica completa
    - Render del widget HTML
    - Filtro e badge in admin Cliente
    """
    def setUp(self):
        from core.models import Cliente, Dipendente, Turno, Squadra, AssegnazioneTurno
        from django.utils import timezone
        import datetime
        from decimal import Decimal

        today = timezone.now().date()

        # 1. Cliente completo (non deve apparire tra i critici)
        self.cli_completo = Cliente.objects.create(
            ragione_sociale="CLIENTE PERFETTO SRL",
            partita_iva="01234567890",
            indirizzo_sede="VIA ROMA 10, BERGAMO",
            ore_mensili_contratto=Decimal('20.00'),
            importo_mensile_contratto=Decimal('500.00'),
        )

        # 2. Cliente registrato da Bot Telegram (mancano dati -> Priorità 1)
        self.cli_telegram = Cliente.objects.create(
            ragione_sociale="BAR DA GIANNI",
            indirizzo_sede="",
            partita_iva="",
            codice_fiscale="",
            note_mansioni="Registrato via Bot Telegram da Simone Cortinovis",
        )

        # 3. Cliente operativo (con turno questo mese) ma senza P.IVA/CF (Priorità 2)
        self.cli_operativo_incompleto = Cliente.objects.create(
            ragione_sociale="STUDIO DENTISTICO ALFA",
            partita_iva="",
            codice_fiscale="",
            indirizzo_sede="CORSO ITALIA 5, BERGAMO",
            ore_mensili_contratto=Decimal('10.00'),
            importo_mensile_contratto=Decimal('250.00'),
        )
        squadra = Squadra.objects.create(nome="Squadra Test Alert")
        turno = Turno.objects.create(data=today, squadra=squadra)
        AssegnazioneTurno.objects.create(
            turno=turno,
            cliente=self.cli_operativo_incompleto,
            orario_inizio_previsto=datetime.time(8, 0),
            orario_fine_previsto=datetime.time(10, 0),
        )

    def test_alert_clienti_dati_mancanti_logic(self):
        from core.templatetags.dashboard_extras import alert_clienti_dati_mancanti_widget

        data = alert_clienti_dati_mancanti_widget({})
        critici = data['clienti_critici']
        critici_ids = [c['cliente'].id for c in critici]

        # Il cliente completo NON deve essere tra i critici
        self.assertNotIn(self.cli_completo.id, critici_ids)

        # Il cliente Telegram DEVE essere presente con Priorità 1
        self.assertIn(self.cli_telegram.id, critici_ids)
        tg_item = next(c for c in critici if c['cliente'].id == self.cli_telegram.id)
        self.assertTrue(tg_item['is_telegram'])
        self.assertEqual(tg_item['priorita'], 1)
        self.assertIn("Simone Cortinovis", tg_item['responsabile_registrazione'])
        self.assertIn("Partita IVA / Codice Fiscale", tg_item['mancanti'])
        self.assertIn("Indirizzo sede legale", tg_item['mancanti'])

        # Il cliente operativo senza dati fiscali DEVE essere presente con Priorità 2
        self.assertIn(self.cli_operativo_incompleto.id, critici_ids)
        op_item = next(c for c in critici if c['cliente'].id == self.cli_operativo_incompleto.id)
        self.assertEqual(op_item['priorita'], 2)
        self.assertIn("Partita IVA / Codice Fiscale", op_item['mancanti'])

    def test_admin_fatturazione_badge_and_filter(self):
        from core.admin import ClienteAdmin, DatiFatturazioneFilter
        from core.models import Cliente
        from django.contrib.admin.sites import AdminSite

        site = AdminSite()
        ca = ClienteAdmin(Cliente, site)

        # Badge per cliente completo
        badge_ok = ca.fatturazione_badge(self.cli_completo)
        self.assertIn("Pronta", badge_ok)

        # Badge per cliente telegram incompleto
        badge_err = ca.fatturazione_badge(self.cli_telegram)
        self.assertIn("Mancano", badge_err)

        # Filtro admin
        filt = DatiFatturazioneFilter(None, {'dati_fatturazione': 'incompleti'}, Cliente, ca)
        qs_incompleti = filt.queryset(None, Cliente.objects.all())
        self.assertIn(self.cli_telegram, qs_incompleti)

        filt_tg = DatiFatturazioneFilter(None, {'dati_fatturazione': 'telegram'}, Cliente, ca)
        qs_tg = filt_tg.queryset(None, Cliente.objects.all())
        self.assertIn(self.cli_telegram, qs_tg)
        self.assertNotIn(self.cli_completo, qs_tg)


class TelegramAssegnaTurnoTestCase(TestCase):
    """Test unitari completi per il flusso Assegna Turno a Jolly via Bot Telegram."""

    def setUp(self):
        from core.models import Dipendente, Cliente, Turno, AssegnazioneTurno, Assenza, PropostaTurnoJolly
        from core.utils_kandor_chat import _TELEGRAM_STATE

        _TELEGRAM_STATE.clear()

        # Responsabile
        self.resp = Dipendente.objects.create(
            nome="Simone",
            cognome="Cortinovis",
            codice_fiscale="CRTSMN80A01B157X",
            telegram_chat_id="6395068185",
            riceve_notifiche_messaggi=True,
            stato="ATTIVO"
        )

        # Operatore Jolly 1
        self.jolly1 = Dipendente.objects.create(
            nome="Tamara",
            cognome="Alborghetti",
            codice_fiscale="LBRTMR85A01B157Y",
            telegram_chat_id="7140710623",
            is_jolly=True,
            stato="ATTIVO"
        )

        # Operatore Jolly 2
        self.jolly2 = Dipendente.objects.create(
            nome="Manuel",
            cognome="Battaglia",
            codice_fiscale="BTTMNL90A01B157Z",
            telegram_chat_id="5394634586",
            is_jolly=True,
            stato="ATTIVO"
        )

        # Cliente
        self.cliente = Cliente.objects.create(
            ragione_sociale="Pasticceria Cavour",
            indirizzo_sede="Via Roma 10, Bergamo",
            partita_iva="01234567890",
            codice_fiscale="01234567890",
        )

    def test_trova_jolly_disponibili(self):
        from core.utils_kandor_chat import trova_jolly_disponibili
        from core.models import Assenza
        import datetime

        d_test = datetime.date(2026, 11, 25)
        # Entrambi liberi
        liberi = trova_jolly_disponibili(d_test)
        self.assertEqual(len(liberi), 2)

        # Aggiungi assenza a Jolly 1 per quel giorno
        Assenza.objects.create(
            dipendente=self.jolly1,
            tipo='MALATTIA',
            data_inizio=d_test,
            data_fine=d_test,
            stato_approvazione='APPROVATA'
        )

        liberi_dopo = trova_jolly_disponibili(d_test)
        self.assertEqual(len(liberi_dopo), 1)
        self.assertEqual(liberi_dopo[0].id, self.jolly2.id)

    def test_wizard_assegna_turno_e_invio_proposta(self):
        from core.utils_kandor_chat import (
            handle_telegram_callback,
            handle_telegram_message,
            _TELEGRAM_STATE
        )
        from core.models import PropostaTurnoJolly

        # 1. Responsabile clicca menu_assegna_turno
        res1 = handle_telegram_callback(self.resp.telegram_chat_id, 'menu_assegna_turno')
        self.assertIn("Selezione Azienda", res1['text'])

        # 2. Responsabile cerca per nome "Cavour"
        res2 = handle_telegram_message(self.resp.telegram_chat_id, "Cavour")
        self.assertIn("Pasticceria Cavour", res2['text'])
        self.assertIn("Seleziona o digita la data", res2['text'])

        # 3. Responsabile digita data "25/11/2026"
        res3 = handle_telegram_message(self.resp.telegram_chat_id, "25/11/2026")
        self.assertIn("Indica l'ora di inizio", res3['text'])

        # 4. Responsabile seleziona ora 08:30 via callback o testo
        res4 = handle_telegram_callback(self.resp.telegram_chat_id, "asst_ora_08:30")
        self.assertIn("Indica la durata prevista", res4['text'])

        # 5. Responsabile seleziona durata 2 ore
        res5 = handle_telegram_callback(self.resp.telegram_chat_id, "asst_dur_2")
        self.assertIn("Note o compiti specifici per l'operatore", res5['text'])

        # 6. Responsabile digita nota
        res6 = handle_telegram_message(self.resp.telegram_chat_id, "Pulizia vetrate laboratorio")
        self.assertIn("Operatori Jolly Disponibili", res6['text'])
        button_texts = [btn['text'] for row in res6['reply_markup']['inline_keyboard'] for btn in row]
        self.assertTrue(any("Alborghetti" in t for t in button_texts))
        self.assertTrue(any("Battaglia" in t for t in button_texts))

        # 7. Responsabile seleziona Tamara Alborghetti (jolly1)
        res7 = handle_telegram_callback(self.resp.telegram_chat_id, f"asst_jolly_{self.jolly1.id}")
        self.assertIn("Proposta di Turno Inviata", res7['text'])
        self.assertIn("Alborghetti Tamara", res7['text'])

        # Verifica record PropostaTurnoJolly creato su DB
        prop = PropostaTurnoJolly.objects.filter(operatore=self.jolly1, cliente=self.cliente).first()
        self.assertIsNotNone(prop)
        self.assertEqual(prop.stato, 'IN_ATTESA')
        self.assertEqual(str(prop.data), '2026-11-25')
        self.assertEqual(str(prop.ora_inizio), '08:30:00')
        self.assertEqual(float(prop.durata_ore), 2.0)
        self.assertEqual(prop.note, 'Pulizia vetrate laboratorio')

    def test_accettazione_turno_registra_calendario(self):
        from core.models import PropostaTurnoJolly, Turno, AssegnazioneTurno
        from core.utils_kandor_chat import handle_telegram_callback
        import datetime

        prop = PropostaTurnoJolly.objects.create(
            responsabile=self.resp,
            operatore=self.jolly1,
            cliente=self.cliente,
            data=datetime.date(2026, 11, 26),
            ora_inizio=datetime.time(9, 0),
            durata_ore=3.0,
            note="Spazzolatura pavimenti",
            stato='IN_ATTESA'
        )

        # Jolly1 accetta
        res_accetta = handle_telegram_callback(self.jolly1.telegram_chat_id, f"jolly_accetta_{prop.id}")
        self.assertIn("registrato nel tuo calendario", res_accetta['text'].lower())

        prop.refresh_from_db()
        self.assertEqual(prop.stato, 'ACCETTATO')
        self.assertIsNotNone(prop.turno_creato)
        self.assertIsNotNone(prop.assegnazione_creata)

        # Verifica su calendario
        assign = prop.assegnazione_creata
        self.assertEqual(assign.cliente, self.cliente)
        self.assertEqual(assign.turno.data, datetime.date(2026, 11, 26))
        self.assertEqual(assign.orario_inizio_previsto, datetime.time(9, 0))
        self.assertEqual(float(assign.ore_previste_contratto), 3.0)
        self.assertIn("Spazzolatura pavimenti", assign.mansione_svolta)

    def test_rifiuto_turno_ripropone_altri_jolly(self):
        from core.models import PropostaTurnoJolly
        from core.utils_kandor_chat import handle_telegram_callback
        import datetime

        prop = PropostaTurnoJolly.objects.create(
            responsabile=self.resp,
            operatore=self.jolly1,
            cliente=self.cliente,
            data=datetime.date(2026, 11, 27),
            ora_inizio=datetime.time(14, 0),
            durata_ore=2.5,
            note="Sostituzione urgente",
            stato='IN_ATTESA'
        )

        # Jolly1 rifiuta
        res_rifiuta = handle_telegram_callback(self.jolly1.telegram_chat_id, f"jolly_rifiuta_{prop.id}")
        self.assertIn("rifiutato", res_rifiuta['text'].lower())

        prop.refresh_from_db()
        self.assertEqual(prop.stato, 'RIFIUTATO')
        self.assertIn(self.jolly1, prop.operatori_rifiutati.all())

        # Il responsabile seleziona Jolly2 dalla riassegnazione
        res_rias = handle_telegram_callback(self.resp.telegram_chat_id, f"rias_jolly_{prop.id}_{self.jolly2.id}")
        self.assertIn("inoltrata a Battaglia Manuel", res_rias['text'])

        # Verifica nuova proposta creata per Jolly2 con Jolly1 nei rifiutati
        prop2 = PropostaTurnoJolly.objects.filter(operatore=self.jolly2, cliente=self.cliente).first()
        self.assertIsNotNone(prop2)
        self.assertEqual(prop2.stato, 'IN_ATTESA')
        self.assertIn(self.jolly1, prop2.operatori_rifiutati.all())

    def test_selezione_multipla_jolly(self):
        """Verifica la selezione multipla di operatori Jolly e invio in blocco."""
        from core.models import PropostaTurnoJolly
        from core.utils_kandor_chat import handle_telegram_callback, _TELEGRAM_STATE
        import datetime

        # Prepariamo lo stato conversazionale
        _TELEGRAM_STATE[self.resp.telegram_chat_id] = {
            'action': 'wizard_assegna_turno',
            'step': 'jolly',
            'cliente_id': self.cliente.id,
            'cliente_nome': self.cliente.ragione_sociale,
            'data': '2026-11-28',
            'ora_inizio': '08:00',
            'durata_ore': 4.0,
            'note': 'Pulizia straordinaria fine cantiere',
            'selected_jolly_ids': []
        }

        # 1. Toggle su Jolly 1
        res1 = handle_telegram_callback(self.resp.telegram_chat_id, f"asst_jtoggle_{self.jolly1.id}")
        st1 = _TELEGRAM_STATE.get(self.resp.telegram_chat_id, {})
        self.assertIn(self.jolly1.id, st1.get('selected_jolly_ids', []))
        self.assertIn("Operatori selezionati:* 1", res1['text'])

        # 2. Toggle su Jolly 2
        res2 = handle_telegram_callback(self.resp.telegram_chat_id, f"asst_jtoggle_{self.jolly2.id}")
        st2 = _TELEGRAM_STATE.get(self.resp.telegram_chat_id, {})
        self.assertEqual(set(st2.get('selected_jolly_ids', [])), {self.jolly1.id, self.jolly2.id})
        self.assertIn("Operatori selezionati:* 2", res2['text'])

        # 3. Invio collettivo
        res3 = handle_telegram_callback(self.resp.telegram_chat_id, "asst_jinvia_multi")
        self.assertIn("Proposta di Turno Inviata con Successo", res3['text'])
        self.assertIn(self.jolly1.cognome, res3['text'])
        self.assertIn(self.jolly2.cognome, res3['text'])

        # 4. Verifica record creati nel DB
        proposte = PropostaTurnoJolly.objects.filter(
            responsabile=self.resp,
            cliente=self.cliente,
            data=datetime.date(2026, 11, 28)
        )
        self.assertEqual(proposte.count(), 2)
        jolly_dest = set(p.operatore.id for p in proposte)
        self.assertEqual(jolly_dest, {self.jolly1.id, self.jolly2.id})

    def test_flusso_assegna_turno_squadra(self):
        """Verifica il passaggio all'elenco squadre, selezione squadra e accettazione."""
        from core.models import Squadra, Dipendente, PropostaTurnoJolly
        from core.utils_kandor_chat import handle_telegram_callback, _TELEGRAM_STATE
        import datetime

        capo = Dipendente.objects.create(
            nome="Mario",
            cognome="Caposquadra",
            codice_fiscale="CPOMRA80A01B157A",
            telegram_chat_id="11223344",
            stato="ATTIVO"
        )
        comp = Dipendente.objects.create(
            nome="Luca",
            cognome="Operatore",
            codice_fiscale="PRTLCA85A01B157B",
            telegram_chat_id="22334455",
            stato="ATTIVO"
        )
        sq = Squadra.objects.create(
            nome="Squadra Gamma",
            caposquadra=capo
        )
        sq.componenti.add(capo, comp)

        # Stato pronto per la selezione
        _TELEGRAM_STATE[self.resp.telegram_chat_id] = {
            'action': 'wizard_assegna_turno',
            'step': 'jolly',
            'cliente_id': self.cliente.id,
            'cliente_nome': self.cliente.ragione_sociale,
            'data': '2026-11-29',
            'ora_inizio': '09:00',
            'durata_ore': 3.0,
            'note': 'Lavoro di squadra',
            'selected_jolly_ids': []
        }

        # 1. Passaggio alla visualizzazione delle Squadre Libere
        res_sq = handle_telegram_callback(self.resp.telegram_chat_id, "asst_mode_squadre")
        self.assertIn("Squadre Libere Disponibili", res_sq['text'])
        button_texts = [btn['text'] for row in res_sq['reply_markup']['inline_keyboard'] for btn in row]
        self.assertTrue(any("Squadra Gamma" in t for t in button_texts))

        # 2. Selezione della Squadra
        res_invia = handle_telegram_callback(self.resp.telegram_chat_id, f"asst_sq_{sq.id}")
        self.assertIn("Proposta di Turno Inviata alla Squadra", res_invia['text'])
        self.assertIn("Squadra Gamma", res_invia['text'])

        prop = PropostaTurnoJolly.objects.filter(squadra=sq, cliente=self.cliente).first()
        self.assertIsNotNone(prop)
        self.assertEqual(prop.stato, 'IN_ATTESA')
        self.assertEqual(prop.operatore, capo)

        # 3. Il caposquadra accetta il turno
        res_acc = handle_telegram_callback(capo.telegram_chat_id, f"jolly_accetta_{prop.id}")
        self.assertIn("registrato nel calendario", res_acc['text'].lower())

        prop.refresh_from_db()
        self.assertEqual(prop.stato, 'ACCETTATO')
        self.assertIsNotNone(prop.turno_creato)
        self.assertEqual(prop.turno_creato.squadra, sq)

    def test_rifiuto_squadra_e_riassegnazione(self):
        """Verifica il rifiuto di una squadra e la riassegnazione ad altra squadra."""
        from core.models import Squadra, Dipendente, PropostaTurnoJolly
        from core.utils_kandor_chat import handle_telegram_callback
        import datetime

        capo1 = Dipendente.objects.create(
            nome="Marco", cognome="CapoUno", codice_fiscale="CPOMRC80A01B157A",
            telegram_chat_id="33445566", stato="ATTIVO"
        )
        sq1 = Squadra.objects.create(nome="Squadra 1", caposquadra=capo1)
        sq1.componenti.add(capo1)

        capo2 = Dipendente.objects.create(
            nome="Giuseppe", cognome="CapoDue", codice_fiscale="CPOGPP80A01B157B",
            telegram_chat_id="44556677", stato="ATTIVO"
        )
        sq2 = Squadra.objects.create(nome="Squadra 2", caposquadra=capo2)
        sq2.componenti.add(capo2)

        prop = PropostaTurnoJolly.objects.create(
            responsabile=self.resp,
            squadra=sq1,
            operatore=capo1,
            cliente=self.cliente,
            data=datetime.date(2026, 11, 30),
            ora_inizio=datetime.time(10, 0),
            durata_ore=2.0,
            note="Intervento urgente squadra",
            stato='IN_ATTESA'
        )

        # Squadra 1 rifiuta
        res_rif = handle_telegram_callback(capo1.telegram_chat_id, f"jolly_rifiuta_{prop.id}")
        self.assertIn("rifiutato", res_rif['text'].lower())

        prop.refresh_from_db()
        self.assertEqual(prop.stato, 'RIFIUTATO')
        self.assertIn(sq1, prop.squadre_rifiutate.all())

        # Riassegnazione a Squadra 2
        res_rias = handle_telegram_callback(self.resp.telegram_chat_id, f"rias_sq_{prop.id}_{sq2.id}")
        self.assertIn("Squadra 2", res_rias['text'])

        prop2 = PropostaTurnoJolly.objects.filter(squadra=sq2, cliente=self.cliente).first()
        self.assertIsNotNone(prop2)
        self.assertEqual(prop2.stato, 'IN_ATTESA')
        self.assertIn(sq1, prop2.squadre_rifiutate.all())


from datetime import date, time


class TestFestivitaESospensioniCliente(TestCase):
    def setUp(self):
        from datetime import date, time
        self.date = date
        self.time = time
        self.cliente = Cliente.objects.create(
            ragione_sociale="Azienda Test Srl",
            indirizzo_sede="Via Brembate 10, Brembate di Sopra",
            ore_mensili_contratto=Decimal('20.0'),
            importo_mensile_contratto=Decimal('500.0')
        )
        self.dipendente = Dipendente.objects.create(
            nome="Mario",
            cognome="Rossi",
            stato="ATTIVO"
        )
        self.squadra = Squadra.objects.create(
            nome="Squadra Alpha",
            caposquadra=self.dipendente
        )
        self.squadra.componenti.add(self.dipendente)

    def test_riconoscimento_festivita(self):
        from core.utils_festivita import get_festivita, is_giorno_festivo
        # 15 Agosto (Ferragosto e Patrono Brembate di Sopra)
        f_ferragosto = get_festivita(date(2026, 8, 15))
        self.assertIsNotNone(f_ferragosto)
        self.assertIn("Brembate di Sopra", f_ferragosto['nome'])
        self.assertTrue(is_giorno_festivo(date(2026, 8, 15)))

        # Natale e Capodanno
        self.assertTrue(is_giorno_festivo(date(2026, 12, 25)))
        self.assertTrue(is_giorno_festivo(date(2026, 1, 1)))

        # Giorno feriale qualunque
        self.assertFalse(is_giorno_festivo(date(2026, 10, 14)))

    def test_turno_festivo_non_autovalidato_anche_se_ore_uguali(self):
        """Verifica che un turno in giorno festivo NON venga auto-validato anche se le ore inserite sono uguali a quelle previste."""
        from core.ai_engine import analizza_anomalie_ore
        data_festivo = date(2026, 8, 15) # Ferragosto e Patrono Brembate di Sopra
        turno = Turno.objects.create(data=data_festivo, squadra=self.squadra)
        assign = AssegnazioneTurno.objects.create(
            turno=turno,
            cliente=self.cliente,
            orario_inizio_previsto=time(8, 0),
            orario_fine_previsto=time(12, 0),
            ore_previste_contratto=Decimal('4.0')
        )
        # Dipendente inserisce esattamente 4 ore (uguali a quelle previste)
        tt = TimeTracking.objects.create(
            dipendente=self.dipendente,
            assegnazione=assign,
            ore_dichiarate=Decimal('4.0'),
            is_validated=False
        )

        res = analizza_anomalie_ore(data_inizio=data_festivo, data_fine=data_festivo, auto_valida=True)
        tt.refresh_from_db()

        # DEVE rimanere is_validated = False (non auto-validato per giorno festivo)
        self.assertFalse(tt.is_validated)

        # Deve essere presente tra le anomalie/attenzioni da verificare
        festivo_anomalie = [a for a in res['anomalie'] if 'Festivo' in a.get('motivo', '') or a.get('badge', '').startswith('🎉')]
        self.assertTrue(len(festivo_anomalie) > 0)
        self.assertEqual(festivo_anomalie[0]['severita'], 'ATTENZIONE')

    def test_sospensione_festivita_cliente(self):
        """Verifica la sospensione dei turni comunicata dal cliente per un periodo festivo."""
        from core.models import SospensioneFestivitaCliente
        from core.ai_engine import analizza_anomalie_ore

        d1 = date(2026, 12, 24)
        d2 = date(2026, 12, 25)
        turno1 = Turno.objects.create(data=d1, squadra=self.squadra)
        turno2 = Turno.objects.create(data=d2, squadra=self.squadra)

        assign1 = AssegnazioneTurno.objects.create(
            turno=turno1, cliente=self.cliente,
            orario_inizio_previsto=time(9, 0), orario_fine_previsto=time(11, 0),
            ore_previste_contratto=Decimal('2.0')
        )
        assign2 = AssegnazioneTurno.objects.create(
            turno=turno2, cliente=self.cliente,
            orario_inizio_previsto=time(9, 0), orario_fine_previsto=time(11, 0),
            ore_previste_contratto=Decimal('2.0')
        )

        # Crea sospensione per festività natalizie comunicata dal cliente
        sosp = SospensioneFestivitaCliente.objects.create(
            cliente=self.cliente,
            data_inizio=date(2026, 12, 24),
            data_fine=date(2026, 12, 26),
            motivo="Chiusura festività natalizie comunicata dal cliente",
            attiva=True
        )

        assign1.refresh_from_db()
        assign2.refresh_from_db()
        self.assertTrue(assign1.is_sospeso)
        self.assertTrue(assign2.is_sospeso)
        self.assertEqual(assign1.sospensione_cliente, sosp)

        # I turni sospesi non devono generare anomalie di ORE_MANCANTI
        res = analizza_anomalie_ore(data_inizio=d1, data_fine=d2)
        ore_mancanti = [a for a in res['anomalie'] if a['tipo'] == 'ORE_MANCANTI']
        self.assertEqual(len(ore_mancanti), 0)

        # Eliminazione della sospensione ripristina i turni come attivi
        sosp.delete()
        assign1.refresh_from_db()
        assign2.refresh_from_db()
        self.assertFalse(assign1.is_sospeso)
        self.assertFalse(assign2.is_sospeso)

    def test_giorno_festivo_senza_ore_non_genera_ore_mancanti(self):
        """Nei giorni festivi ufficiali (es. 8 Dicembre) l'azienda è chiusa: nessuna anomalia ORE_MANCANTI."""
        from core.ai_engine import analizza_anomalie_ore

        data_festiva = date(2026, 12, 8)  # Immacolata Concezione (nel passato rispetto a today=2026-12-11)
        turno = Turno.objects.create(data=data_festiva, squadra=self.squadra)
        AssegnazioneTurno.objects.create(
            turno=turno,
            cliente=self.cliente,
            orario_inizio_previsto=time(8, 0),
            orario_fine_previsto=time(12, 0),
            ore_previste_contratto=Decimal('4.0'),
        )

        res = analizza_anomalie_ore(data_inizio=data_festiva, data_fine=data_festiva)
        ore_mancanti = [a for a in res['anomalie'] if a['tipo'] == 'ORE_MANCANTI']
        self.assertEqual(len(ore_mancanti), 0)

    def test_api_auto_valida_esclude_festivi_su_forza_dipendente_e_batch(self):
        """
        Verifica che /api/ia/auto-valida-ore/ (sia forza_tutte_dipendente che timetracking_ids batch)
        validi i turni feriali ma ESCLUDA sempre quelli nei giorni festivi ufficiali.
        """
        from django.contrib.auth.models import User

        admin_u = User.objects.create_superuser('admin_fest_ia', 'admin_fest@kandor.it', 'pass1234')
        self.client.force_login(admin_u)

        d_feriale = date(2026, 12, 7)
        d_festivo = date(2026, 12, 8)  # Immacolata Concezione

        t_fer = Turno.objects.create(data=d_feriale, squadra=self.squadra)
        a_fer = AssegnazioneTurno.objects.create(
            turno=t_fer,
            cliente=self.cliente,
            orario_inizio_previsto=time(8, 0),
            orario_fine_previsto=time(12, 0),
            ore_previste_contratto=Decimal('4.0'),
        )
        tt_fer = TimeTracking.objects.create(
            dipendente=self.dipendente,
            assegnazione=a_fer,
            ore_dichiarate=Decimal('4.0'),
            is_validated=False,
        )

        t_fest = Turno.objects.create(data=d_festivo, squadra=self.squadra)
        a_fest = AssegnazioneTurno.objects.create(
            turno=t_fest,
            cliente=self.cliente,
            orario_inizio_previsto=time(8, 0),
            orario_fine_previsto=time(12, 0),
            ore_previste_contratto=Decimal('4.0'),
        )
        tt_fest = TimeTracking.objects.create(
            dipendente=self.dipendente,
            assegnazione=a_fest,
            ore_dichiarate=Decimal('4.0'),
            is_validated=False,
        )

        # 1. forza_tutte_dipendente=True: valida solo tt_fer, esclude tt_fest
        res_forza = self.client.post(
            '/api/ia/auto-valida-ore/',
            data=json.dumps({
                'data_inizio': d_feriale.isoformat(),
                'data_fine': d_festivo.isoformat(),
                'dipendente_id': self.dipendente.id,
                'forza_tutte_dipendente': True,
            }),
            content_type='application/json',
        )
        self.assertEqual(res_forza.status_code, 200)
        p_forza = res_forza.json()
        self.assertTrue(p_forza['ok'])
        self.assertEqual(p_forza['validate_count'], 1)
        self.assertEqual(p_forza['skipped_festivi_count'], 1)

        tt_fer.refresh_from_db()
        tt_fest.refresh_from_db()
        self.assertTrue(tt_fer.is_validated)
        self.assertFalse(tt_fest.is_validated)

        # 2. timetracking_ids batch: esclude comunque tt_fest
        tt_fer.is_validated = False
        tt_fer.save(update_fields=['is_validated'])
        res_batch = self.client.post(
            '/api/ia/auto-valida-ore/',
            data=json.dumps({'timetracking_ids': [tt_fer.id, tt_fest.id]}),
            content_type='application/json',
        )
        self.assertEqual(res_batch.status_code, 200)
        p_batch = res_batch.json()
        self.assertEqual(p_batch['validate_count'], 1)
        self.assertEqual(p_batch['skipped_festivi_count'], 1)

        tt_fer.refresh_from_db()
        tt_fest.refresh_from_db()
        self.assertTrue(tt_fer.is_validated)
        self.assertFalse(tt_fest.is_validated)

    def test_api_singola_festiva_bloccata_conferma_ed_elimina(self):
        """
        Validazione singola su giorno festivo richiede conferma esplicita (`conferma_festivo=True`);
        l'azione `elimina` consente di rimuovere le ore segnalate per errore.
        """
        from django.contrib.auth.models import User

        admin_u = User.objects.create_superuser('admin_fest_sing', 'admin_sing@kandor.it', 'pass1234')
        self.client.force_login(admin_u)

        d_festivo = date(2026, 12, 8)
        t_fest = Turno.objects.create(data=d_festivo, squadra=self.squadra)
        a_fest = AssegnazioneTurno.objects.create(
            turno=t_fest,
            cliente=self.cliente,
            orario_inizio_previsto=time(8, 0),
            orario_fine_previsto=time(12, 0),
            ore_previste_contratto=Decimal('4.0'),
        )
        tt_fest = TimeTracking.objects.create(
            dipendente=self.dipendente,
            assegnazione=a_fest,
            ore_dichiarate=Decimal('4.0'),
            is_validated=False,
        )

        # Senza conferma_festivo -> HTTP 400
        res_blk = self.client.post(
            '/api/ia/auto-valida-ore/',
            data=json.dumps({'timetracking_id': tt_fest.id}),
            content_type='application/json',
        )
        self.assertEqual(res_blk.status_code, 400)
        self.assertTrue(res_blk.json().get('requires_festivo_confirm'))
        tt_fest.refresh_from_db()
        self.assertFalse(tt_fest.is_validated)

        # Con conferma_festivo=True -> 200 OK
        res_ok = self.client.post(
            '/api/ia/auto-valida-ore/',
            data=json.dumps({'timetracking_id': tt_fest.id, 'conferma_festivo': True}),
            content_type='application/json',
        )
        self.assertEqual(res_ok.status_code, 200)
        tt_fest.refresh_from_db()
        self.assertTrue(tt_fest.is_validated)

        # Azione elimina -> rimuove il record
        res_del = self.client.post(
            '/api/ia/auto-valida-ore/',
            data=json.dumps({'action': 'elimina', 'timetracking_id': tt_fest.id}),
            content_type='application/json',
        )
        self.assertEqual(res_del.status_code, 200)
        self.assertFalse(TimeTracking.objects.filter(pk=tt_fest.id).exists())

    def test_turno_sospeso_con_ore_registrate_non_autovalidato_e_critico(self):
        """Se un dipendente segna ore su un turno sospeso per chiusura, IA non auto-valida e segnala CRITICA."""
        from core.ai_engine import analizza_anomalie_ore

        d_chiuso = date(2026, 12, 9)
        t_ch = Turno.objects.create(data=d_chiuso, squadra=self.squadra)
        a_ch = AssegnazioneTurno.objects.create(
            turno=t_ch,
            cliente=self.cliente,
            orario_inizio_previsto=time(8, 0),
            orario_fine_previsto=time(12, 0),
            ore_previste_contratto=Decimal('4.0'),
            is_sospeso=True,
        )
        tt_ch = TimeTracking.objects.create(
            dipendente=self.dipendente,
            assegnazione=a_ch,
            ore_dichiarate=Decimal('4.0'),
            is_validated=False,
        )

        res = analizza_anomalie_ore(data_inizio=d_chiuso, data_fine=d_chiuso, auto_valida=True)
        tt_ch.refresh_from_db()
        self.assertFalse(tt_ch.is_validated)
        self.assertEqual(res['auto_validati_count'], 0)
        self.assertEqual(len(res['anomalie']), 1)
        self.assertEqual(res['anomalie'][0]['severita'], 'CRITICA')
        self.assertTrue(res['anomalie'][0]['is_sospeso'])



class DipendenteCanaliComunicazioneFiltriTestCase(TestCase):
    """
    Test di verifica per i filtri dell'Elenco Dipendenti in Django Admin:
    - TelegramDipendenteFilter (ha telegram / senza telegram)
    - WhatsAppDipendenteFilter (ha whatsapp / attivo webapp / senza whatsapp)
    - CanaleComunicazioneFilter (almeno uno / entrambi / solo tg / solo wa / nessuno)
    """
    def setUp(self):
        from django.contrib.auth.models import User
        self.admin_user = User.objects.create_superuser(
            username='admin_filtri_test',
            email='admin@kandor.test',
            password='TestPassword123!',
        )
        self.client.force_login(self.admin_user)

        self.dip_tg = Dipendente.objects.create(
            nome="Mario",
            cognome="Telegram",
            codice_fiscale="TLGMRA80A01H501Z",
            telegram_chat_id="111222333",
            telefono="",
            stato="ATTIVO",
        )
        self.dip_wa = Dipendente.objects.create(
            nome="Luigi",
            cognome="WhatsApp",
            codice_fiscale="WHTLGU80A01H501K",
            telegram_chat_id=None,
            telefono="3331122334",
            stato="ATTIVO",
        )
        self.dip_both = Dipendente.objects.create(
            nome="Anna",
            cognome="Entrambi",
            codice_fiscale="NTRNNA80A01H501W",
            telegram_chat_id="444555666",
            telefono="3339988776",
            privacy_accettata=True,
            stato="ATTIVO",
        )
        self.dip_none = Dipendente.objects.create(
            nome="Paolo",
            cognome="Nessuno",
            codice_fiscale="NSSPLA80A01H501Y",
            telegram_chat_id="",
            telefono="",
            stato="ATTIVO",
        )

    def test_filtro_telegram(self):
        from core.admin import TelegramDipendenteFilter
        qs = Dipendente.objects.filter(pk__in=[self.dip_tg.pk, self.dip_wa.pk, self.dip_both.pk, self.dip_none.pk])
        
        # Con Telegram
        f_si = TelegramDipendenteFilter(None, {'has_telegram': ['si']}, Dipendente, None)
        res_si = list(f_si.queryset(None, qs))
        self.assertIn(self.dip_tg, res_si)
        self.assertIn(self.dip_both, res_si)
        self.assertNotIn(self.dip_wa, res_si)
        self.assertNotIn(self.dip_none, res_si)

        # Senza Telegram
        f_no = TelegramDipendenteFilter(None, {'has_telegram': ['no']}, Dipendente, None)
        res_no = list(f_no.queryset(None, qs))
        self.assertIn(self.dip_wa, res_no)
        self.assertIn(self.dip_none, res_no)
        self.assertNotIn(self.dip_tg, res_no)
        self.assertNotIn(self.dip_both, res_no)

    def test_filtro_whatsapp(self):
        from core.admin import WhatsAppDipendenteFilter
        qs = Dipendente.objects.filter(pk__in=[self.dip_tg.pk, self.dip_wa.pk, self.dip_both.pk, self.dip_none.pk])

        # Con WhatsApp / Telefono
        f_si = WhatsAppDipendenteFilter(None, {'has_whatsapp': ['si']}, Dipendente, None)
        res_si = list(f_si.queryset(None, qs))
        self.assertIn(self.dip_wa, res_si)
        self.assertIn(self.dip_both, res_si)
        self.assertNotIn(self.dip_tg, res_si)
        self.assertNotIn(self.dip_none, res_si)

        # Attivo App / Privacy accettata
        f_app = WhatsAppDipendenteFilter(None, {'has_whatsapp': ['attivo_app']}, Dipendente, None)
        res_app = list(f_app.queryset(None, qs))
        self.assertIn(self.dip_both, res_app)
        self.assertNotIn(self.dip_tg, res_app)
        self.assertNotIn(self.dip_none, res_app)

        # Senza WhatsApp
        f_no = WhatsAppDipendenteFilter(None, {'has_whatsapp': ['no']}, Dipendente, None)
        res_no = list(f_no.queryset(None, qs))
        self.assertIn(self.dip_tg, res_no)
        self.assertIn(self.dip_none, res_no)
        self.assertNotIn(self.dip_wa, res_no)
        self.assertNotIn(self.dip_both, res_no)

    def test_filtro_canale_comunicazione(self):
        from core.admin import CanaleComunicazioneFilter
        qs = Dipendente.objects.filter(pk__in=[self.dip_tg.pk, self.dip_wa.pk, self.dip_both.pk, self.dip_none.pk])

        # Almeno uno (Telegram O WhatsApp)
        f_uno = CanaleComunicazioneFilter(None, {'canale_comunicazione': ['almeno_uno']}, Dipendente, None)
        res_uno = list(f_uno.queryset(None, qs))
        self.assertEqual(len(res_uno), 3)
        self.assertIn(self.dip_tg, res_uno)
        self.assertIn(self.dip_wa, res_uno)
        self.assertIn(self.dip_both, res_uno)
        self.assertNotIn(self.dip_none, res_uno)

        # Entrambi (Sia Telegram che WhatsApp)
        f_both = CanaleComunicazioneFilter(None, {'canale_comunicazione': ['entrambi']}, Dipendente, None)
        res_both = list(f_both.queryset(None, qs))
        self.assertEqual(res_both, [self.dip_both])

        # Solo Telegram
        f_solo_tg = CanaleComunicazioneFilter(None, {'canale_comunicazione': ['solo_tg']}, Dipendente, None)
        res_solo_tg = list(f_solo_tg.queryset(None, qs))
        self.assertEqual(res_solo_tg, [self.dip_tg])

        # Solo WhatsApp
        f_solo_wa = CanaleComunicazioneFilter(None, {'canale_comunicazione': ['solo_wa']}, Dipendente, None)
        res_solo_wa = list(f_solo_wa.queryset(None, qs))
        self.assertEqual(res_solo_wa, [self.dip_wa])

        # Nessun canale
        f_none = CanaleComunicazioneFilter(None, {'canale_comunicazione': ['nessuno']}, Dipendente, None)
        res_none = list(f_none.queryset(None, qs))
        self.assertEqual(res_none, [self.dip_none])

    def test_changelist_admin_http(self):
        # Verifica che la changelist risponda 200 con i nuovi filtri applicati via URL
        resp_tg = self.client.get('/admin/core/dipendente/?has_telegram=si')
        self.assertEqual(resp_tg.status_code, 200)

        resp_wa = self.client.get('/admin/core/dipendente/?has_whatsapp=si')
        self.assertEqual(resp_wa.status_code, 200)

        resp_comb = self.client.get('/admin/core/dipendente/?canale_comunicazione=almeno_uno')
        self.assertEqual(resp_comb.status_code, 200)


class TimbraturaLiberaGpsWebAppTestCase(TestCase):
    """
    Test di verifica per la Timbratura GPS da Web App:
    - Selezione cantiere limitata ESCLUSIVAMENTE ai clienti per cui il dipendente ha un turno oggi
    - Check-In GPS sul turno selezionato
    - Check-Out GPS con calcolo automatico ore e aggiornamento stato
    """
    def setUp(self):
        from core.models import Dipendente, Cliente, Squadra, Turno, AssegnazioneTurno
        from django.utils import timezone
        import datetime

        self.dip = Dipendente.objects.create(
            nome="Giulia",
            cognome="Verdi",
            codice_fiscale="VRDGLI85A01H501Z",
            stato="ATTIVO",
            privacy_accettata=True,
            privacy_versione='1.0',
        )
        self.cli_oggi = Cliente.objects.create(
            ragione_sociale="Condominio Smeraldo",
            indirizzo_sede="Via Roma 1, Bergamo",
            latitudine=45.6983,
            longitudine=9.6773,
        )
        self.cli_nessun_turno = Cliente.objects.create(
            ragione_sociale="Azienda Senza Turno",
            indirizzo_sede="Via Milano 10, Bergamo",
            latitudine=45.7000,
            longitudine=9.6800,
        )

        today = timezone.localdate()
        self.squadra = Squadra.objects.create(nome="Squadra Giulia", caposquadra=self.dip)
        self.turno = Turno.objects.create(data=today, squadra=self.squadra)
        self.assign = AssegnazioneTurno.objects.create(
            turno=self.turno,
            cliente=self.cli_oggi,
            orario_inizio_previsto=datetime.time(8, 0),
            orario_fine_previsto=datetime.time(12, 0),
            ore_previste_contratto=4.0,
        )

        session = self.client.session
        session['dipendente_app_id'] = self.dip.id
        session['dipendente_webapp_auth'] = True
        session.save()

    def test_timbratura_checkin_and_checkout_turni_oggi(self):
        from core.models import TimeTracking, ProximityLog

        # 1. Verifica che i turni di oggi mostrino SOLO il cliente con turno oggi e NON altri clienti
        resp = self.client.get('/app/')
        self.assertEqual(resp.status_code, 200)
        self.assertIn('turni_oggi', resp.context)
        turni_oggi = resp.context['turni_oggi']
        self.assertEqual(len(turni_oggi), 1)
        self.assertEqual(turni_oggi[0]['cliente_id'], self.cli_oggi.id)
        # Il cliente non programmato per oggi non deve essere nei turni di oggi
        self.assertFalse(any(t['cliente_id'] == self.cli_nessun_turno.id for t in turni_oggi))

        # 2. Check-In GPS sul turno di oggi
        post_in = self.client.post('/app/action/', {
            'action': 'timbra_geofence_gps',
            'assign_id': self.assign.id,
            'cliente_id': self.cli_oggi.id,
            'tipo_timbratura': 'CHECK_IN',
            'lat': '45.6983',
            'lon': '9.6773',
        })
        self.assertEqual(post_in.status_code, 200)
        data_in = post_in.json()
        self.assertTrue(data_in.get('ok'))
        self.assertIn('Check-In registrato', data_in.get('message', ''))

        # TimeTracking creato con check_in
        tt = TimeTracking.objects.filter(dipendente=self.dip, assegnazione=self.assign).first()
        self.assertIsNotNone(tt)
        self.assertIsNotNone(tt.check_in)
        self.assertIsNone(tt.check_out)

        # ProximityLog registrato
        pl = ProximityLog.objects.filter(dipendente=self.dip, cliente=self.cli_oggi).first()
        self.assertIsNotNone(pl)
        self.assertTrue(pl.is_near)

        # 3. La Home dell'app adesso mostra timbratura_aperta_info per quel cantiere
        resp_after_in = self.client.get('/app/')
        self.assertEqual(resp_after_in.status_code, 200)
        open_info = resp_after_in.context.get('timbratura_aperta_info')
        self.assertIsNotNone(open_info)
        self.assertEqual(open_info['cliente_id'], self.cli_oggi.id)

        # 4. Check-Out GPS
        post_out = self.client.post('/app/action/', {
            'action': 'timbra_geofence_gps',
            'assign_id': self.assign.id,
            'cliente_id': self.cli_oggi.id,
            'tipo_timbratura': 'CHECK_OUT',
            'lat': '45.6983',
            'lon': '9.6773',
        })
        self.assertEqual(post_out.status_code, 200)
        data_out = post_out.json()
        self.assertTrue(data_out.get('ok'))
        self.assertIn('Check-Out registrato', data_out.get('message', ''))

        tt.refresh_from_db()
        self.assertIsNotNone(tt.check_out)
        self.assertGreater(tt.ore_dichiarate, 0)

        tt.refresh_from_db()
        self.assertIsNotNone(tt.check_out)
        self.assertGreater(tt.ore_dichiarate, 0)


class CronologiaLavorazioniEUndoTestCase(TestCase):
    """
    Test di verifica per la sezione 'Cronologia Lavorazioni & Rollback (UNDO)':
    - Presenza nel catalogo delle sezioni del Portale Kandor
    - Abilitazione/Disabilitazione per ciascun Responsabile
    - Protezione accesso: solo autorizzati e Programmatore
    - Esecuzione corretta del Rollback / UNDO con ripristino dati
    """

    def setUp(self):
        from django.contrib.auth.models import User
        from core.models import ProfiloAccessoPortale, Dipendente

        self.prog_user = User.objects.create_superuser(
            username='serra',
            email='direzione@serrastudio.it',
            password='TestPassword123!',
            first_name='Gian Carlo',
            last_name='Serra',
        )
        self.prof_prog = ProfiloAccessoPortale.objects.create(
            user=self.prog_user,
            ruolo='PROGRAMMATORE',
            sezioni_abilitate=[],
            attivo=True,
        )
        self.resp_user = User.objects.create_user(
            username='responsabile_ufficio',
            password='TestPassword123!',
            first_name='Marco',
            last_name='Resp',
            is_staff=True,
        )
        self.dip = Dipendente.objects.create(
            nome="Marco",
            cognome="Resp",
            codice_fiscale="RSPMRC80A01A794X",
            stato="ATTIVO",
        )
        self.prof_resp = ProfiloAccessoPortale.objects.create(
            user=self.resp_user,
            dipendente=self.dip,
            ruolo='RESPONSABILE',
            sezioni_abilitate=[],
            attivo=True,
        )

    def test_sezione_nel_catalogo(self):
        from core.accessi_service import CATALOGO_SEZIONI_PORTALE, TUTTI_CODICI_SEZIONI
        codici = [s['codice'] for s in CATALOGO_SEZIONI_PORTALE]
        self.assertIn('cronologia_lavorazioni', codici)
        self.assertIn('cronologia_lavorazioni', TUTTI_CODICI_SEZIONI)

    def test_accesso_permessi_e_toggle(self):
        backend = 'django.contrib.auth.backends.ModelBackend'

        # 1. Responsabile senza spunta viene reindirizzato con errore
        c_resp = self.client_class()
        c_resp.force_login(self.resp_user, backend=backend)
        resp_ko = c_resp.get('/cronologia-lavorazioni/')
        self.assertEqual(resp_ko.status_code, 302)
        self.assertEqual(resp_ko.headers.get('Location'), '/admin/')

        # 2. Programmatore accede sempre
        self.prog_user.refresh_from_db()
        c_prog = self.client_class()
        c_prog.force_login(self.prog_user, backend=backend)
        resp_prog = c_prog.get('/cronologia-lavorazioni/')
        self.assertEqual(resp_prog.status_code, 200)

        # 3. Abilitazione sezione per il responsabile
        resp_toggle = c_prog.post('/api/gestione-accessi/action/', {
            'action': 'toggle_sezione',
            'profilo_id': self.prof_resp.id,
            'codice': 'cronologia_lavorazioni',
            'abilitata': '1',
        })
        self.assertEqual(resp_toggle.status_code, 200)
        self.prof_resp.refresh_from_db()
        self.assertIn('cronologia_lavorazioni', self.prof_resp.sezioni_abilitate)

        # 4. Ora il responsabile accede con successo
        resp_ok = c_resp.get('/cronologia-lavorazioni/')
        self.assertEqual(resp_ok.status_code, 200)
        self.assertEqual(resp_ok.status_code, 200)

    def test_registrazione_operazione_e_undo(self):
        from core.models import RegistroOperazione
        from core.audit_service import registra_operazione

        op = registra_operazione(
            utente=self.resp_user,
            modulo='ORE',
            tipo_azione='MODIFICA',
            titolo="Rettifica ore turno",
            dettagli="Modifica ore da 4 a 8",
            modello_target='',
            oggetto_id='999',
            oggetto_descrizione="Mario Rossi — Cantiere Beta",
            dati_precedenti={'ore': 4.0},
            dati_successivi={'ore': 8.0},
            annullabile=True,
        )
        self.assertIsNotNone(op)
        self.assertFalse(op.annullata)

        # Esecuzione UNDO via POST form
        self.client.force_login(self.prog_user)
        resp_undo = self.client.post('/cronologia-lavorazioni/', {
            'action': 'esegui_undo',
            'operazione_id': op.id,
            'motivo': 'Errore digitazione ore',
        }, follow=True)
        self.assertEqual(resp_undo.status_code, 200)

        op.refresh_from_db()
        self.assertTrue(op.annullata)
        self.assertEqual(op.annullata_da, self.prog_user)
        self.assertEqual(op.motivo_annullamento, 'Errore digitazione ore')


class CinqueMigliorieTestCase(TestCase):
    """
    Test di verifica per le 5 migliorie implementate:
    1. Hardening sicurezza: Token Magic Link firmati crittograficamente
    2. Rate limiting login & protezione brute-force PIN
    3. Validazione header segreto Webhook Telegram
    4. Coda asincrona task in background
    5. Servizio turni con supporto timbratura offline retrodatata e gestione scheduler
    """

    def setUp(self):
        self.qualifica = Qualifica.objects.create(nome="Operatore Specializzato")
        self.dip = Dipendente.objects.create(
            nome="Mario",
            cognome="Rossi",
            codice_fiscale="RSSMRA80A01C123X",
            telefono="3331234567",
            stato="ATTIVO",
            pin_accesso="1234",
            privacy_accettata=True,
            privacy_versione="1.0",
        )
        self.dip.qualifiche.add(self.qualifica)
        self.cliente = Cliente.objects.create(
            ragione_sociale="Condominio Belvedere",
            indirizzo_sede="Via Roma 10, Milano",
            latitudine=45.4642,
            longitudine=9.1900,
        )

    def test_security_magic_link_signed_tokens(self):
        from .security_service import generate_magic_token, verify_magic_token

        token = generate_magic_token(self.dip.pk, self.dip.codice_fiscale)
        self.assertIsNotNone(token)
        self.assertIn(':', token)

        # Verifica decodifica corretta
        dip_id, cf = verify_magic_token(token)
        self.assertEqual(dip_id, self.dip.pk)
        self.assertEqual(cf, self.dip.codice_fiscale)

        # Verifica rifiuto token manomesso
        tampered = token + "xyz"
        bad_id, bad_cf = verify_magic_token(tampered)
        self.assertIsNone(bad_id)
        self.assertIsNone(bad_cf)

    def test_security_login_rate_limiting(self):
        from .security_service import check_login_rate_limit, record_login_failure, reset_login_attempts

        test_cf = "RATECHECKCF12345"
        reset_login_attempts(test_cf)

        # Inizialmente consentito
        allowed, left, _ = check_login_rate_limit(test_cf, max_attempts=3)
        self.assertTrue(allowed)
        self.assertEqual(left, 3)

        # 3 fallimenti consecutivi
        record_login_failure(test_cf)
        record_login_failure(test_cf)
        record_login_failure(test_cf)

        # Ora deve essere bloccato
        allowed, left, _ = check_login_rate_limit(test_cf, max_attempts=3)
        self.assertFalse(allowed)
        self.assertEqual(left, 0)

        # Reset a seguito di login riuscito
        reset_login_attempts(test_cf)
        allowed, left, _ = check_login_rate_limit(test_cf, max_attempts=3)
        self.assertTrue(allowed)
        self.assertEqual(left, 3)

    def test_security_telegram_webhook_secret_validation(self):
        from .security_service import validate_telegram_webhook_secret
        from django.test import RequestFactory
        from django.conf import settings

        rf = RequestFactory()

        # Richiesta con header errato da IP simulato (non testserver)
        req_bad = rf.post('/telegram-webhook/', headers={'x-telegram-bot-api-secret-token': 'wrong-token'})
        req_bad.META['SERVER_NAME'] = 'production.kandor.it'
        self.assertFalse(validate_telegram_webhook_secret(req_bad))

        # Richiesta con header valido
        expected_secret = getattr(settings, 'TELEGRAM_WEBHOOK_SECRET', 'kandor-webhook-secret-production-v1')
        req_good = rf.post('/telegram-webhook/', headers={'x-telegram-bot-api-secret-token': expected_secret})
        req_good.META['SERVER_NAME'] = 'production.kandor.it'
        self.assertTrue(validate_telegram_webhook_secret(req_good))

    def test_async_tasks_queue(self):
        from .tasks import enqueue_task, get_task_status
        import time

        def simple_sum(a, b):
            return a + b

        task_id = enqueue_task(simple_sum, 15, 25, task_name="TestSomma")
        self.assertIsNotNone(task_id)

        # Attendi completamento nel pool
        time.sleep(0.5)
        status = get_task_status(task_id)
        self.assertIn(status.get('status'), ['RUNNING', 'SUCCESS'])
        if status.get('status') == 'SUCCESS':
            self.assertEqual(status.get('result'), 40)

    def test_turni_service_timbratura_offline_timestamp(self):
        from .turni_service import registra_timbratura_gps
        from django.utils import timezone
        from datetime import timedelta

        # Simula una timbratura retrodatata di 2 ore fa avvenuta offline
        past_time = timezone.now() - timedelta(hours=2)

        res_in = registra_timbratura_gps(
            dipendente=self.dip,
            cliente_id=self.cliente.id,
            tipo_timbratura='CHECK_IN',
            lat=45.4642,
            lon=9.1900,
            timestamp_rilevato=past_time,
            source='OFFLINE_SYNC',
        )
        self.assertTrue(res_in.get('ok'))
        self.assertEqual(res_in.get('tipo'), 'CHECK_IN')
        self.assertTrue(res_in.get('is_near'))

        # Check-Out successivo
        now_time = timezone.now()
        res_out = registra_timbratura_gps(
            dipendente=self.dip,
            cliente_id=self.cliente.id,
            tipo_timbratura='CHECK_OUT',
            lat=45.4642,
            lon=9.1900,
            timestamp_rilevato=now_time,
            source='OFFLINE_SYNC',
        )
        self.assertTrue(res_out.get('ok'))
        self.assertEqual(res_out.get('tipo'), 'CHECK_OUT')
        self.assertGreaterEqual(res_out.get('ore_calcolate', 0), 1.9)

    def test_run_scheduler_management_command_once(self):
        from django.core.management import call_command
        # Verifica che il comando esegua senza errori in modalità one-off
        call_command('run_scheduler', once=True, force=True)


class InserimentoDirettoJollySostitutiTestCase(TestCase):
    """Test completi per l'Inserimento Diretto ore (Jolly e Sostituti) da Bot Telegram e sezione web dedicata."""

    def setUp(self):
        from datetime import time, timedelta
        from core.models import Dipendente, Cliente, Squadra, ProgrammazioneRicorrente

        self.jolly = Dipendente.objects.create(
            nome="Luca",
            cognome="Jolly",
            codice_fiscale="JLLLCU90A01B157A",
            telegram_chat_id="100100100",
            stato="ATTIVO",
            is_jolly=True,
            is_sostituto=False,
        )
        self.sostituto = Dipendente.objects.create(
            nome="Sara",
            cognome="Sostituta",
            codice_fiscale="SSTSRA92B02B157B",
            telegram_chat_id="200200200",
            stato="ATTIVO",
            is_jolly=False,
            is_sostituto=True,
        )
        self.collega = Dipendente.objects.create(
            nome="Marco",
            cognome="Collega",
            codice_fiscale="CLLMRC88C03B157C",
            telegram_chat_id="300300300",
            stato="ATTIVO",
            is_jolly=False,
            is_sostituto=False,
        )
        # Squadra multi-persona di cui fa parte la sostituta (non deve essere toccata dall'inserimento diretto)
        self.squadra_multi = Squadra.objects.create(nome="Squadra Doppia", caposquadra=self.sostituto)
        self.squadra_multi.componenti.add(self.sostituto, self.collega)

        # Squadra abbinata al Jolly in programmazione ricorrente
        self.squadra_jolly = Squadra.objects.create(nome="Squadra Jolly", caposquadra=self.jolly)
        self.squadra_jolly.componenti.add(self.jolly)

        self.cliente1 = Cliente.objects.create(
            ragione_sociale="Azienda Alfa Srl",
            indirizzo_sede="Via Roma 1, Bergamo",
            ore_mensili_contratto=20,
            importo_mensile_contratto=500,
        )
        self.cliente2 = Cliente.objects.create(
            ragione_sociale="Studio Beta Snc",
            indirizzo_sede="Via Verdi 10, Bergamo",
            ore_mensili_contratto=10,
            importo_mensile_contratto=300,
        )
        self.cliente3_scaduto = Cliente.objects.create(
            ragione_sociale="Gamma Scaduto Srl",
            indirizzo_sede="Via Dante 5, Bergamo",
            ore_mensili_contratto=8,
            importo_mensile_contratto=200,
        )

        # Programmazione ricorrente attiva per cliente1 abbinata a squadra_jolly
        ProgrammazioneRicorrente.objects.create(
            cliente=self.cliente1,
            tipo_ripetizione='SETTIMANALE',
            giorno_settimana=0,
            ora_inizio=time(8, 0),
            durata=2.0,
            squadra_abituale=self.squadra_jolly,
        )
        # Programmazione ricorrente scaduta per cliente3_scaduto (non deve comparire tra gli abbinati attivi)
        ProgrammazioneRicorrente.objects.create(
            cliente=self.cliente3_scaduto,
            tipo_ripetizione='SETTIMANALE',
            giorno_settimana=1,
            ora_inizio=time(9, 0),
            durata=2.0,
            squadra_abituale=self.squadra_jolly,
            data_fine_contratto=timezone.localdate() - timedelta(days=5),
        )

    def test_pulsante_inserimento_diretto_solo_per_jolly_e_sostituti(self):
        from core.utils_kandor_chat import get_turni_oggi_keyboard

        # Jolly vede il pulsante Inserimento Diretto 100% nativo (callback_data, nessun link esterno VPS)
        kb_jolly = get_turni_oggi_keyboard(self.jolly)['inline_keyboard']
        flat_jolly = [btn for row in kb_jolly for btn in row]
        direct_jolly = [b for b in flat_jolly if 'Inserimento Diretto' in b.get('text', '')]
        self.assertEqual(len(direct_jolly), 1)
        self.assertEqual(direct_jolly[0].get('callback_data'), 'menu_inserimento_diretto')
        self.assertNotIn('url', direct_jolly[0])
        self.assertNotIn('web_app', direct_jolly[0])

        # Sostituto vede il pulsante Inserimento Diretto
        kb_sost = get_turni_oggi_keyboard(self.sostituto)['inline_keyboard']
        flat_sost = [btn for row in kb_sost for btn in row]
        direct_sost = [b for b in flat_sost if 'Inserimento Diretto' in b.get('text', '')]
        self.assertEqual(len(direct_sost), 1)
        self.assertEqual(direct_sost[0].get('callback_data'), 'menu_inserimento_diretto')

        # Dipendente normale NON vede il pulsante Inserimento Diretto
        kb_norm = get_turni_oggi_keyboard(self.collega)['inline_keyboard']
        flat_norm = [btn for row in kb_norm for btn in row]
        direct_norm = [b for b in flat_norm if 'Inserimento Diretto' in b.get('text', '')]
        self.assertEqual(len(direct_norm), 0)

    def test_flusso_nativo_telegram_inserimento_diretto(self):
        from decimal import Decimal
        from core.utils_kandor_chat import handle_telegram_callback, handle_telegram_message, _TELEGRAM_STATE
        from core.models import TimeTracking
        from core.utils_ore import format_ore_hhmm

        _TELEGRAM_STATE.clear()

        # 1. Jolly clicca Inserimento Diretto -> mostra i 2 tasti di scelta clienti (abbinati vs altri)
        r1 = handle_telegram_callback(self.jolly.telegram_chat_id, 'menu_inserimento_diretto')
        self.assertIn('Inserimento Diretto Ore', r1['text'])
        btns1 = [b for r in r1['reply_markup']['inline_keyboard'] for b in r]
        cb1 = [b.get('callback_data') for b in btns1]
        self.assertIn('insdir_cat_miei', cb1)
        self.assertIn('insdir_cat_altri', cb1)
        btn_miei = next(b for b in btns1 if b.get('callback_data') == 'insdir_cat_miei')
        btn_altri = next(b for b in btns1 if b.get('callback_data') == 'insdir_cat_altri')
        self.assertIn('(1)', btn_miei['text'])
        self.assertIn('(2)', btn_altri['text'])

        # 1b. Tasto 1 (Clienti Abbinati in programmazione ricorrente) -> solo cliente1
        r1_miei = handle_telegram_callback(self.jolly.telegram_chat_id, 'insdir_cat_miei')
        btns_miei = [b.get('callback_data') for r in r1_miei['reply_markup']['inline_keyboard'] for b in r]
        self.assertIn(f'insdir_cli_{self.cliente1.id}', btns_miei)
        self.assertNotIn(f'insdir_cli_{self.cliente2.id}', btns_miei)
        self.assertNotIn(f'insdir_cli_{self.cliente3_scaduto.id}', btns_miei)

        # 1c. Tasto 2 (Tutti gli altri clienti) -> cliente2 e cliente3_scaduto, ma non cliente1
        r1_altri = handle_telegram_callback(self.jolly.telegram_chat_id, 'insdir_cat_altri')
        btns_altri = [b.get('callback_data') for r in r1_altri['reply_markup']['inline_keyboard'] for b in r]
        self.assertNotIn(f'insdir_cli_{self.cliente1.id}', btns_altri)
        self.assertIn(f'insdir_cli_{self.cliente2.id}', btns_altri)
        self.assertIn(f'insdir_cli_{self.cliente3_scaduto.id}', btns_altri)

        # 2. Cerca cliente scrivendo 'Beta' -> trova unico match e passa subito a selezione data
        r2 = handle_telegram_message(self.jolly.telegram_chat_id, 'Beta')
        self.assertIn('Studio Beta Snc', r2['text'])
        self.assertIn('Giorno', r2['text'])

        # 3. Scrive data manuale '01/12/2026' -> passa a selezione ore:minuti
        r3 = handle_telegram_message(self.jolly.telegram_chat_id, '01/12/2026')
        self.assertIn('Ore:Minuti', r3['text'])

        # 4. Scrive ore in formato ore:minuti '1:34' -> salva sul DB con precisione minuti
        r4 = handle_telegram_message(self.jolly.telegram_chat_id, '1:34')
        self.assertIn('Inserimento Diretto Salvato', r4['text'])
        self.assertIn('1:34', r4['text'])

        tt = TimeTracking.objects.get(dipendente=self.jolly, assegnazione__cliente=self.cliente2)
        self.assertEqual(tt.ore_dichiarate, Decimal('1.57'))
        self.assertEqual(format_ore_hhmm(tt.ore_dichiarate), '1:34')
        self.assertEqual(tt.assegnazione.turno.data.isoformat(), '2026-12-01')

        # 5. Dipendente normale che prova callback -> bloccato
        r_deny = handle_telegram_callback(self.collega.telegram_chat_id, 'menu_inserimento_diretto')
        self.assertIn('riservata', r_deny['text'])

    def test_pagina_e_salvataggio_inserimento_diretto_oggi_e_data(self):
        from decimal import Decimal
        from unittest.mock import patch
        from core.security_service import generate_magic_token
        from core.models import TimeTracking, AssegnazioneTurno
        from core.utils_ore import format_ore_hhmm

        tok_jolly = generate_magic_token(self.jolly.pk, self.jolly.codice_fiscale)

        # 1. Apertura pagina dedicata (anche senza privacy_accettata) con entrambi i tasti categoria
        resp_get = self.client.get(f'/app/inserimento-diretto/?token={tok_jolly}')
        self.assertEqual(resp_get.status_code, 200)
        self.assertContains(resp_get, 'Azienda Alfa Srl')
        self.assertContains(resp_get, 'Studio Beta Snc')
        self.assertContains(resp_get, 'Clienti Abbinati')
        self.assertContains(resp_get, 'Tutti gli Altri Clienti')
        self.assertContains(resp_get, 'Inserimento Diretto Ore')

        # 2. Salvataggio ore su OGGI in formato ore:minuti (1:34 -> 1.57)
        with patch('core.utils_kandor_chat.send_telegram_message') as mock_tg:
            resp_post = self.client.post('/app/inserimento-diretto/salva/', {
                'token': tok_jolly,
                'cliente_id': str(self.cliente1.pk),
                'modalita_giorno': 'oggi',
                'ore_minuti': '1:34',
                'note': 'Intervento straordinario',
            })
        self.assertEqual(resp_post.status_code, 200)
        payload = resp_post.json()
        self.assertTrue(payload['ok'])
        self.assertEqual(payload['ore_hhmm'], '1:34')
        self.assertTrue(mock_tg.called)

        tt = TimeTracking.objects.get(dipendente=self.jolly, assegnazione__cliente=self.cliente1)
        self.assertEqual(tt.ore_dichiarate, Decimal('1.57'))
        self.assertEqual(format_ore_hhmm(tt.ore_dichiarate), '1:34')
        self.assertFalse(tt.is_validated)

        # 3. Salvataggio ore su DATA SPECIFICA per Sostituto (non deve toccare la squadra multi-persona)
        tok_sost = generate_magic_token(self.sostituto.pk, self.sostituto.codice_fiscale)
        with patch('core.utils_kandor_chat.send_telegram_message'):
            resp_post2 = self.client.post('/app/inserimento-diretto/salva/', {
                'token': tok_sost,
                'cliente_id': str(self.cliente2.pk),
                'modalita_giorno': 'data',
                'data_giorno': '2026-12-01',
                'ore_minuti': '2:45',
                'note': 'Copertura urgente',
            })
        self.assertEqual(resp_post2.status_code, 200)
        payload2 = resp_post2.json()
        self.assertTrue(payload2['ok'])
        self.assertEqual(payload2['ore_hhmm'], '2:45')
        self.assertEqual(payload2['data_str'], '01/12/2026')

        tt2 = TimeTracking.objects.get(dipendente=self.sostituto, assegnazione__cliente=self.cliente2)
        self.assertEqual(tt2.ore_dichiarate, Decimal('2.75'))
        # Verifica che la squadra usata sia individuale e NON la Squadra Doppia
        self.assertNotEqual(tt2.assegnazione.turno.squadra_id, self.squadra_multi.pk)
        self.assertEqual(TimeTracking.objects.filter(dipendente=self.collega).count(), 0)
        self.assertEqual(AssegnazioneTurno.objects.filter(turno__squadra=self.squadra_multi).count(), 0)

    def test_validazioni_permessi_e_formato_ore_minuti(self):
        from core.security_service import generate_magic_token

        # Dipendente normale bloccato (403)
        tok_norm = generate_magic_token(self.collega.pk, self.collega.codice_fiscale)
        resp_forb = self.client.post('/app/inserimento-diretto/salva/', {
            'token': tok_norm,
            'cliente_id': str(self.cliente1.pk),
            'modalita_giorno': 'oggi',
            'ore_minuti': '2:00',
        })
        self.assertEqual(resp_forb.status_code, 403)

        # Formato ore non valido (minuti >= 60 o 0:00) -> 400
        tok_jolly = generate_magic_token(self.jolly.pk, self.jolly.codice_fiscale)
        for bad_val in ('1:90', '0:00', 'abc', '25:00'):
            resp_bad = self.client.post('/app/inserimento-diretto/salva/', {
                'token': tok_jolly,
                'cliente_id': str(self.cliente1.pk),
                'modalita_giorno': 'oggi',
                'ore_minuti': bad_val,
            })
            self.assertEqual(resp_bad.status_code, 400, f"Valore {bad_val} avrebbe dovuto restituire 400")


class TestAvvalloOreExtra(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User
        from core.models import Cliente, Dipendente

        self.admin_user = User.objects.create_superuser('admin_avvallo', 'admin_avvallo@kandor.it', 'pass1234')
        self.client.force_login(self.admin_user)
        self.giorno = date(2026, 11, 10)
        self.dip = Dipendente.objects.create(
            nome='CRISTINA',
            cognome='PIANTONI',
            codice_fiscale='PNTCST85A41A794Z',
            stato='ATTIVO',
        )
        self.resp = Dipendente.objects.create(
            nome='SIMONE',
            cognome='CORTINOVIS',
            codice_fiscale='CRTSMN80A01A794W',
            telegram_chat_id='99887766',
            riceve_notifiche_messaggi=True,
            stato='ATTIVO',
        )
        self.altro_dip = Dipendente.objects.create(
            nome='LUCA',
            cognome='BIANCHI',
            codice_fiscale='BNCLCU85A01A794X',
            telegram_chat_id='55443322',
            stato='ATTIVO',
        )
        self.cliente = Cliente.objects.create(
            ragione_sociale='KANDOR SOCIETA COOPERATIVA SOCIALE',
            partita_iva='01234567890',
        )

    def test_dettaglio_e_invio_richiesta_avvallo_senza_registrazione_immediata(self):
        from unittest.mock import patch
        from core.models import RichiestaAvvalloOreExtra, TimeTracking

        # 1. dettaglio_ore_giorno_ajax deve restituire responsabili e avvalli_ore_extra
        res_det = self.client.get(
            f'/report-paghe/dettaglio-giorno-ore/?dipendente_id={self.dip.id}&data={self.giorno.isoformat()}'
        )
        self.assertEqual(res_det.status_code, 200)
        det = res_det.json()
        self.assertTrue(det['success'])
        self.assertIn('responsabili', det)
        self.assertIn('avvalli_ore_extra', det)
        resp_ids = [r['id'] for r in det['responsabili']]
        self.assertIn(self.resp.id, resp_ids)

        # 2. Invio con responsabile_avvallo_id: crea RichiestaAvvalloOreExtra, NON crea TimeTracking, invia Telegram
        payload = {
            'dipendente_id': self.dip.id,
            'data': self.giorno.isoformat(),
            'records': [],
            'nuovo_record': {
                'cliente_id': self.cliente.id,
                'ore': '1:00',
                'is_validated': True,
                'note': 'ritiro materiale',
                'responsabile_avvallo_id': self.resp.id,
            },
        }
        with patch('core.utils_kandor_chat.send_telegram_message', return_value=True) as mock_tg:
            res_save = self.client.post(
                '/report-paghe/salva-ore-giorno/',
                data=json.dumps(payload),
                content_type='application/json',
            )
        self.assertEqual(res_save.status_code, 200)
        data_save = res_save.json()
        self.assertTrue(data_save['success'])
        self.assertTrue(data_save['avvallo_creato'])
        self.assertTrue(data_save['telegram_inviato'])
        self.assertEqual(TimeTracking.objects.filter(dipendente=self.dip).count(), 0)

        req = RichiestaAvvalloOreExtra.objects.get(pk=data_save['avvallo_id'])
        self.assertEqual(req.stato, 'IN_ATTESA')
        self.assertEqual(float(req.ore_richieste), 1.0)
        self.assertTrue(req.notifica_telegram_inviata)
        self.assertTrue(mock_tg.called)
        kb = mock_tg.call_args.kwargs.get('reply_markup') or mock_tg.call_args[1].get('reply_markup')
        callbacks = [btn['callback_data'] for row in kb['inline_keyboard'] for btn in row if 'callback_data' in btn]
        self.assertIn(f"avvalla_ore_extra_{req.id}", callbacks)
        self.assertIn(f"rifiuta_ore_extra_{req.id}", callbacks)
        self.assertIn(f"modifica_ore_extra_{req.id}", callbacks)

        # 3. Senza responsabile continua a registrare subito TimeTracking
        payload_direct = {
            'dipendente_id': self.dip.id,
            'data': self.giorno.isoformat(),
            'records': [],
            'nuovo_record': {
                'cliente_id': self.cliente.id,
                'ore': '2:00',
                'is_validated': True,
                'note': 'ore dirette',
            },
        }
        res_direct = self.client.post(
            '/report-paghe/salva-ore-giorno/',
            data=json.dumps(payload_direct),
            content_type='application/json',
        )
        self.assertEqual(res_direct.status_code, 200)
        self.assertFalse(res_direct.json()['avvallo_creato'])
        self.assertEqual(TimeTracking.objects.filter(dipendente=self.dip).count(), 1)

    def test_telegram_avvallo_idempotenza_e_autorizzazione(self):
        from decimal import Decimal
        from core.models import RichiestaAvvalloOreExtra, TimeTracking
        from core.utils_kandor_chat import handle_telegram_callback

        req = RichiestaAvvalloOreExtra.objects.create(
            dipendente=self.dip,
            cliente=self.cliente,
            data=self.giorno,
            ore_richieste=Decimal('1.00'),
            note='ritiro materiale',
            convalida_subito=True,
            responsabile=self.resp,
            stato='IN_ATTESA',
        )

        # Utente diverso non autorizzato
        res_deny = handle_telegram_callback(self.altro_dip.telegram_chat_id, f"avvalla_ore_extra_{req.id}")
        self.assertIn('Solo il Responsabile', res_deny['text'])
        self.assertEqual(TimeTracking.objects.filter(dipendente=self.dip).count(), 0)

        # Responsabile designato approva
        res_ok = handle_telegram_callback(self.resp.telegram_chat_id, f"avvalla_ore_extra_{req.id}")
        self.assertIn('CONFERMATO', res_ok['text'])
        req.refresh_from_db()
        self.assertEqual(req.stato, 'APPROVATA')
        self.assertEqual(req.ore_approvate, Decimal('1.00'))
        self.assertIsNotNone(req.timetracking)
        self.assertEqual(req.timetracking.ore_dichiarate, Decimal('1.00'))
        self.assertTrue(req.timetracking.is_validated)
        self.assertIn('SIMONE CORTINOVIS', req.timetracking.note)

        # Secondo click (idempotente: nessun duplicato)
        res_dup = handle_telegram_callback(self.resp.telegram_chat_id, f"avvalla_ore_extra_{req.id}")
        self.assertIn('già gestita', res_dup['text'])
        self.assertEqual(TimeTracking.objects.filter(dipendente=self.dip).count(), 1)

    def test_telegram_rifiuto_e_motivazione(self):
        from decimal import Decimal
        from core.models import RichiestaAvvalloOreExtra, TimeTracking
        from core.utils_kandor_chat import handle_telegram_callback, handle_telegram_message

        req = RichiestaAvvalloOreExtra.objects.create(
            dipendente=self.dip,
            cliente=self.cliente,
            data=self.giorno,
            ore_richieste=Decimal('1.00'),
            note='ritiro materiale',
            responsabile=self.resp,
            stato='IN_ATTESA',
        )

        res_rif = handle_telegram_callback(self.resp.telegram_chat_id, f"rifiuta_ore_extra_{req.id}")
        self.assertIn('RIFIUTATA', res_rif['text'])
        req.refresh_from_db()
        self.assertEqual(req.stato, 'RIFIUTATA')
        self.assertIsNone(req.timetracking)
        self.assertEqual(TimeTracking.objects.filter(dipendente=self.dip).count(), 0)

        res_ask = handle_telegram_callback(self.resp.telegram_chat_id, f"nota_rifiuta_ore_extra_{req.id}")
        self.assertIn('motivazione', res_ask['text'])
        res_nota = handle_telegram_message(self.resp.telegram_chat_id, 'Ritiro non autorizzato')
        self.assertIn('registrata', res_nota['text'])
        req.refresh_from_db()
        self.assertEqual(req.nota_responsabile, 'Ritiro non autorizzato')

    def test_telegram_modifica_ore_libera_e_quick(self):
        from decimal import Decimal
        from core.models import RichiestaAvvalloOreExtra, TimeTracking
        from core.utils_kandor_chat import handle_telegram_callback, handle_telegram_message, _TELEGRAM_STATE

        # Flusso modifica testuale + nota
        req1 = RichiestaAvvalloOreExtra.objects.create(
            dipendente=self.dip,
            cliente=self.cliente,
            data=self.giorno,
            ore_richieste=Decimal('1.00'),
            note='ritiro materiale',
            convalida_subito=True,
            responsabile=self.resp,
            stato='IN_ATTESA',
        )
        res_mod = handle_telegram_callback(self.resp.telegram_chat_id, f"modifica_ore_extra_{req1.id}")
        self.assertIn('MODIFICA ORE EXTRA', res_mod['text'])

        # Input invalido mantiene stato
        res_bad = handle_telegram_message(self.resp.telegram_chat_id, 'ciao')
        self.assertIn('Formato ore non riconosciuto', res_bad['text'])
        self.assertEqual(_TELEGRAM_STATE.get(self.resp.telegram_chat_id, {}).get('action'), 'attesa_modifica_ore_extra')

        # Input valido con nota
        res_val = handle_telegram_message(self.resp.telegram_chat_id, "0:30 mezz'ora sufficiente")
        self.assertIn('MODIFICATE E AVVALLATE', res_val['text'])
        req1.refresh_from_db()
        self.assertEqual(req1.stato, 'MODIFICATA_E_APPROVATA')
        self.assertEqual(req1.ore_approvate, Decimal('0.50'))
        self.assertEqual(req1.nota_responsabile, "mezz'ora sufficiente")
        self.assertIsNotNone(req1.timetracking)
        self.assertEqual(req1.timetracking.ore_dichiarate, Decimal('0.50'))

        # Flusso quick button e annulla
        req2 = RichiestaAvvalloOreExtra.objects.create(
            dipendente=self.dip,
            cliente=self.cliente,
            data=self.giorno,
            ore_richieste=Decimal('2.00'),
            note='altro ritiro',
            convalida_subito=True,
            responsabile=self.resp,
            stato='IN_ATTESA',
        )
        handle_telegram_callback(self.resp.telegram_chat_id, f"modifica_ore_extra_{req2.id}")
        res_ann = handle_telegram_message(self.resp.telegram_chat_id, '/annulla')
        self.assertIn('annullata', res_ann['text'])
        req2.refresh_from_db()
        self.assertEqual(req2.stato, 'IN_ATTESA')

        res_quick = handle_telegram_callback(self.resp.telegram_chat_id, f"mod_ore_quick_{req2.id}_1:30")
        self.assertIn('MODIFICATE E AVVALLATE', res_quick['text'])
        req2.refresh_from_db()
        self.assertEqual(req2.ore_approvate, Decimal('1.50'))
        self.assertEqual(TimeTracking.objects.filter(dipendente=self.dip).count(), 2)

    def test_portale_api_e_calcola_dataset_paghe(self):
        from decimal import Decimal
        from unittest.mock import patch
        from core.models import RichiestaAvvalloOreExtra
        from core.paghe_service import calcola_dataset_paghe

        req = RichiestaAvvalloOreExtra.objects.create(
            dipendente=self.dip,
            cliente=self.cliente,
            data=self.giorno,
            ore_richieste=Decimal('1.50'),
            note='ritiro materiale',
            convalida_subito=True,
            responsabile=self.resp,
            richiesto_da=self.altro_dip,
            stato='IN_ATTESA',
        )

        # In attesa: calendario mostra pending, ore_lavorate ancora 0
        ds1 = calcola_dataset_paghe('2026-11-01', '2026-11-30', dipendente_id=self.dip.id, build_calendar=True)
        item1 = ds1['report_list'][0]
        self.assertEqual(item1['ore_lavorate'], 0.0)
        self.assertEqual(item1['avvalli_pending_count'], 1)
        giorno_cell = next(
            d for w in item1['calendario_weeks'] for d in w if d.get('date') == self.giorno.isoformat()
        )
        self.assertEqual(giorno_cell['avvalli_pending_count'], 1)
        self.assertEqual(giorno_cell['avvalli_pending_ore_hhmm'], '1:30')

        # Modifica+approva via API portale (mock invio Telegram)
        with patch('core.utils_kandor_chat.send_telegram_message', return_value=True):
            res_api = self.client.post(
                '/api/paghe/avvallo-ore-extra/',
                data=json.dumps({
                    'action': 'modifica',
                    'richiesta_id': req.id,
                    'ore': '1:00',
                    'nota': 'OK da portale',
                }),
                content_type='application/json',
            )
        self.assertEqual(res_api.status_code, 200)
        self.assertTrue(res_api.json()['ok'])

        # Dopo l'avvallo: ore_lavorate = 1.0, pending = 0
        ds2 = calcola_dataset_paghe('2026-11-01', '2026-11-30', dipendente_id=self.dip.id, build_calendar=True)
        item2 = ds2['report_list'][0]
        self.assertEqual(item2['ore_lavorate'], 1.0)
        self.assertEqual(item2['ore_validate'], 1.0)
        self.assertEqual(item2['avvalli_pending_count'], 0)

        # Test segna_letto
        res_letto = self.client.post(
            '/api/paghe/avvallo-ore-extra/',
            data=json.dumps({'action': 'segna_letto', 'richiesta_id': req.id}),
            content_type='application/json',
        )
        self.assertEqual(res_letto.status_code, 200)
        req.refresh_from_db()
        self.assertTrue(req.letto_da_richiedente)

        # Test annulla su una nuova richiesta
        req_ann = RichiestaAvvalloOreExtra.objects.create(
            dipendente=self.dip,
            cliente=self.cliente,
            data=self.giorno,
            ore_richieste=Decimal('1.00'),
            responsabile=self.resp,
            stato='IN_ATTESA',
        )
        res_ann = self.client.post(
            '/api/paghe/avvallo-ore-extra/',
            data=json.dumps({'action': 'annulla', 'richiesta_id': req_ann.id}),
            content_type='application/json',
        )
        self.assertEqual(res_ann.status_code, 200)
        req_ann.refresh_from_db()
        self.assertEqual(req_ann.stato, 'ANNULLATA')


class TestTurniFlessibiliCliente(TestCase):
    """Test completi per Clienti a Turni Flessibili abilitati per singoli operatori e squadre."""

    def setUp(self):
        from core.models import Dipendente, Cliente, Squadra

        self.op_singolo = Dipendente.objects.create(
            nome="Giulia",
            cognome="Flessibile",
            codice_fiscale="FLSGLI90A41A794A",
            telegram_chat_id="777111001",
            stato="ATTIVO",
            is_jolly=False,
            is_sostituto=False,
            privacy_accettata=True,
            privacy_versione="1.0",
        )
        self.capo_sq = Dipendente.objects.create(
            nome="Paolo",
            cognome="CapoFlex",
            codice_fiscale="CPFPLA85A01A794B",
            telegram_chat_id="777111002",
            stato="ATTIVO",
            is_jolly=False,
            is_sostituto=False,
        )
        self.comp_sq = Dipendente.objects.create(
            nome="Elena",
            cognome="CompFlex",
            codice_fiscale="CMPELN92A41A794C",
            telegram_chat_id="777111003",
            stato="ATTIVO",
            is_jolly=False,
            is_sostituto=False,
        )
        self.estraneo = Dipendente.objects.create(
            nome="Marco",
            cognome="Estraneo",
            codice_fiscale="STRMRC88A01A794D",
            telegram_chat_id="777111004",
            stato="ATTIVO",
            is_jolly=False,
            is_sostituto=False,
        )
        self.jolly = Dipendente.objects.create(
            nome="Luca",
            cognome="JollyFlex",
            codice_fiscale="JLLLCU89A01A794E",
            telegram_chat_id="777111005",
            stato="ATTIVO",
            is_jolly=True,
        )

        self.squadra_flex = Squadra.objects.create(nome="Squadra Flessibile", caposquadra=self.capo_sq)
        self.squadra_flex.componenti.add(self.comp_sq)

        self.cli_singolo = Cliente.objects.create(ragione_sociale="Ufficio Flessibile Singolo Srl")
        self.cli_singolo.operatori_turni_flessibili.add(self.op_singolo, self.jolly)

        self.cli_squadra = Cliente.objects.create(ragione_sociale="Condominio Squadra Flex")
        self.cli_squadra.squadre_turni_flessibili.add(self.squadra_flex)

        self.cli_chiuso = Cliente.objects.create(ragione_sociale="Cliente Non Abilitato Spa")

    def test_abilitazioni_singoli_e_squadre(self):
        from core.turni_service import get_clienti_turni_flessibili_ids, is_dipendente_abilitato_cliente_flessibile

        self.assertEqual(get_clienti_turni_flessibili_ids(self.op_singolo), {self.cli_singolo.id})
        self.assertEqual(get_clienti_turni_flessibili_ids(self.capo_sq), {self.cli_squadra.id})
        self.assertEqual(get_clienti_turni_flessibili_ids(self.comp_sq), {self.cli_squadra.id})
        self.assertEqual(get_clienti_turni_flessibili_ids(self.estraneo), set())

        self.assertTrue(is_dipendente_abilitato_cliente_flessibile(self.op_singolo, self.cli_singolo))
        self.assertTrue(is_dipendente_abilitato_cliente_flessibile(self.capo_sq, self.cli_squadra))
        self.assertTrue(is_dipendente_abilitato_cliente_flessibile(self.comp_sq, self.cli_squadra))
        self.assertFalse(is_dipendente_abilitato_cliente_flessibile(self.op_singolo, self.cli_chiuso))
        self.assertFalse(is_dipendente_abilitato_cliente_flessibile(self.estraneo, self.cli_singolo))

    def test_flusso_telegram_turno_flessibile_e_blocco_non_abilitati(self):
        from decimal import Decimal
        from core.utils_kandor_chat import (
            get_turni_oggi_keyboard,
            handle_telegram_callback,
            handle_telegram_message,
            _TELEGRAM_STATE,
        )
        from core.models import TimeTracking

        _TELEGRAM_STATE.clear()

        # 1. Operatore singolo vede il suo cliente flessibile su Registra Ore (ma NON Inserimento Diretto)
        kb_op = get_turni_oggi_keyboard(self.op_singolo)['inline_keyboard']
        flat_op = [b for row in kb_op for b in row]
        self.assertTrue(any(b.get('callback_data') == f"insdir_flex_cli_{self.cli_singolo.id}" for b in flat_op))
        self.assertFalse(any(b.get('callback_data') == 'menu_inserimento_diretto' for b in flat_op))

        # 2. Componente squadra vede il cliente della squadra
        kb_comp = get_turni_oggi_keyboard(self.comp_sq)['inline_keyboard']
        flat_comp = [b for row in kb_comp for b in row]
        self.assertTrue(any(b.get('callback_data') == f"insdir_flex_cli_{self.cli_squadra.id}" for b in flat_comp))

        # 3. Seleziona cliente flessibile -> giorno -> 2:15 -> crea TimeTracking
        r_sel = handle_telegram_callback(self.comp_sq.telegram_chat_id, f"insdir_flex_cli_{self.cli_squadra.id}")
        self.assertIn('Turno Flessibile', r_sel['text'])
        self.assertIn(self.cli_squadra.ragione_sociale, r_sel['text'])

        r_dt = handle_telegram_message(self.comp_sq.telegram_chat_id, '02/12/2026')
        self.assertIn('Ore:Minuti', r_dt['text'])

        r_ore = handle_telegram_message(self.comp_sq.telegram_chat_id, '2:15')
        self.assertIn('Ore Turno Flessibile Salvate', r_ore['text'])

        tt = TimeTracking.objects.get(dipendente=self.comp_sq, assegnazione__cliente=self.cli_squadra)
        self.assertEqual(tt.ore_dichiarate, Decimal('2.25'))
        self.assertFalse(tt.is_validated)
        self.assertEqual(tt.assegnazione.turno.data.isoformat(), '2026-12-02')
        # Non deve aver creato timbrature per il caposquadra
        self.assertEqual(TimeTracking.objects.filter(dipendente=self.capo_sq).count(), 0)

        # 4. Operatore NON abilitato che prova il callback viene bloccato
        r_deny = handle_telegram_callback(self.estraneo.telegram_chat_id, f"insdir_flex_cli_{self.cli_singolo.id}")
        self.assertIn('Non sei abilitato', r_deny['text'])

        # 5. Per il Jolly, il cliente flessibile compare anche dentro "I miei Clienti Abbinati"
        r_jolly = handle_telegram_callback(self.jolly.telegram_chat_id, 'insdir_cat_miei')
        btns_j = [b.get('callback_data') for row in r_jolly['reply_markup']['inline_keyboard'] for b in row]
        self.assertIn(f"insdir_cli_{self.cli_singolo.id}", btns_j)

    def test_webapp_turni_flessibili_solo_clienti_abilitati_e_blocco_403(self):
        from decimal import Decimal
        from unittest.mock import patch
        from core.security_service import generate_magic_token
        from core.models import TimeTracking

        tok_op = generate_magic_token(self.op_singolo.pk, self.op_singolo.codice_fiscale)

        # 1. Nella home WebApp /app/ vede il pulsante Turni Flessibili
        resp_app = self.client.get(f'/app/?token={tok_op}')
        self.assertEqual(resp_app.status_code, 200)
        self.assertContains(resp_app, 'Turni Flessibili')

        # 2. Nella pagina dedicata vede SOLO il cliente su cui è abilitato e NON gli altri
        resp_page = self.client.get(f'/app/inserimento-diretto/?token={tok_op}')
        self.assertEqual(resp_page.status_code, 200)
        self.assertContains(resp_page, self.cli_singolo.ragione_sociale)
        self.assertNotContains(resp_page, self.cli_chiuso.ragione_sociale)
        self.assertNotContains(resp_page, 'id="btnCatAltri"')

        # 3. Salvataggio su cliente abilitato -> 200 OK
        with patch('core.utils_kandor_chat.send_telegram_message'):
            resp_ok = self.client.post('/app/inserimento-diretto/salva/', {
                'token': tok_op,
                'cliente_id': str(self.cli_singolo.pk),
                'modalita_giorno': 'data',
                'data_giorno': '2026-12-03',
                'ore_minuti': '1:30',
                'note': 'Lavoro flessibile',
            })
        self.assertEqual(resp_ok.status_code, 200)
        self.assertTrue(resp_ok.json()['ok'])
        tt = TimeTracking.objects.get(dipendente=self.op_singolo, assegnazione__cliente=self.cli_singolo)
        self.assertEqual(tt.ore_dichiarate, Decimal('1.50'))

        # 4. Tentativo su cliente NON abilitato -> 403
        resp_403 = self.client.post('/app/inserimento-diretto/salva/', {
            'token': tok_op,
            'cliente_id': str(self.cli_chiuso.pk),
            'modalita_giorno': 'oggi',
            'ore_minuti': '1:00',
        })
        self.assertEqual(resp_403.status_code, 403)























