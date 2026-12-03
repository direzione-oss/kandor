from django.contrib import admin, messages
from django import forms
from django.utils.html import format_html
from django.utils.safestring import mark_safe
from django.http import HttpResponseRedirect
from django.db import IntegrityError
from django.db.models import Q
from django.core.exceptions import ValidationError

class KandorBaseAdmin(admin.ModelAdmin):
    """
    Base ModelAdmin per Kandor.
    Intercetta eccezioni di salvataggio (es. vincoli di integrità DB, dati duplicati)
    mostrando un messaggio chiaro in cima alla pagina senza mandare in crash l'applicazione con 500.
    """
    def changeform_view(self, request, object_id=None, form_url='', extra_context=None):
        try:
            return super().changeform_view(request, object_id, form_url, extra_context)
        except Exception as e:
            err_msg = str(e)
            if 'UNIQUE constraint failed' in err_msg or 'unique' in err_msg.lower():
                err_msg = "È già presente un elemento con gli stessi dati univoci (es. Codice Fiscale, Targa, o combinazione unica già esistente)."
            messages.error(request, f"⚠️ Errore nel salvataggio dei dati: {err_msg}")
            referer = request.META.get('HTTP_REFERER')
            if referer and request.method == 'POST':
                return HttpResponseRedirect(referer)
            raise

from .models import (
    Dipendente, Qualifica, Cliente, Mezzo, 
    Squadra, Turno, AssegnazioneTurno, TimeTracking,
    ProgrammazioneRicorrente, RichiestaStraordinaria, Assenza,
    ResponsabileArea, RichiestaSostituzione, Titolare, ModificaCedolino,
    CorsoFormazione, CorsoDipendente, calcola_data_scadenza_corso,
    ensure_default_corsi_formazione, ensure_corsi_per_dipendente,
    ModelloProcedura, PassoModelloProcedura, ProceduraAvviata, PassoProceduraAvviata,
    ensure_default_procedure, LottoBustePaga, CedolinoDipendente,
    ProdottoMagazzino, DotazioneCantiere, ConsegnaRichiestaMateriale, DotazionePersonaleDipendente,
    IspezioneQualitaCantiere, PreventivoCommerciale, VoceAmbientePreventivo,
    ensure_default_prodotti_magazzino,
    TelegramConversationState, SchedulerExecutionLog,
    StoricoContrattoCliente,
    PropostaTurnoJolly,
    SospensioneFestivitaCliente,
    FestivitaPersonalizzata,
    RichiestaAvvalloOreExtra,
)

@admin.register(ModificaCedolino)
class ModificaCedolinoAdmin(KandorBaseAdmin):
    list_display = (
        'dipendente', 'data_inizio', 'data_fine',
        'giorni_lavorati_override', 'ore_lavorate_override', 'ore_validate_override',
        'giorni_ferie_override', 'giorni_permesso_override', 'giorni_malattia_override', 'giorni_104_override',
        'modificato_da', 'updated_at'
    )
    list_filter = ('data_inizio', 'data_fine', 'modificato_da')
    search_fields = ('dipendente__cognome', 'dipendente__nome', 'note')
    readonly_fields = ('created_at', 'updated_at')


@admin.register(Titolare)
class TitolareAdmin(KandorBaseAdmin):
    list_display = ('nome', 'user', 'telegram_chat_id', 'notifiche_attive')
    list_editable = ('notifiche_attive',)
    search_fields = ('nome', 'user__username')
    actions = ['invia_test_notifica', 'invia_riepilogo_ora']

    def invia_test_notifica(self, request, queryset):
        from .services import notifica_titolari
        notifica_titolari('🔔 Test notifica Kandor — sistema operativo!')
        self.message_user(request, 'Notifica di test inviata.')
    invia_test_notifica.short_description = 'Invia notifica di test'

    def invia_riepilogo_ora(self, request, queryset):
        from django.core.management import call_command
        call_command('riepilogo_settimanale')
        self.message_user(request, 'Riepilogo settimanale inviato ora.')
    invia_riepilogo_ora.short_description = 'Invia riepilogo settimanale adesso'

@admin.register(Assenza)
class AssenzaAdmin(KandorBaseAdmin):
    list_display = (
        'dipendente', 'tipo', 'data_inizio', 'data_fine',
        'get_orario_display', 'source', 'stato_approvazione',
        'avvallo_action_button', 'is_processed'
    )
    list_filter = ('stato_approvazione', 'tipo', 'data_inizio', 'is_processed', 'source')
    search_fields = ('dipendente__cognome', 'dipendente__nome', 'note')
    readonly_fields = ('source', 'created_at', 'approvata_da_admin_il')
    actions = ['avvalla_assenze_action', 'gestisci_sostituti_periodo']

    fieldsets = (
        ('👤 Dipendente e Tipo', {
            'fields': ('dipendente', 'tipo', 'source', 'stato_approvazione', 'approvata_da_admin_il', 'is_processed')
        }),
        ('📅 Periodo Assenza', {
            'fields': ('data_inizio', 'data_fine')
        }),
        ('🕒 Orario e Ore Permesso (se applicabile)', {
            'fields': ('ora_inizio', 'ora_fine'),
            'description': 'Specificare orario di inizio e fine per assenze ad ore (es. Permessi).'
        }),
        ('📝 Dettagli', {
            'fields': ('note', 'created_at')
        }),
    )

    def avvallo_action_button(self, obj):
        from .services import get_richieste_sostituzione_per_assenza
        is_avvallata = obj.stato_approvazione in ('APPROVATA_AMMINISTRAZIONE', 'APPROVATA')
        if is_avvallata:
            richieste = list(get_richieste_sostituzione_per_assenza(obj))
            if richieste:
                aperta = next((r for r in richieste if r.stato not in ('ACCETTATA', 'COMPLETATA')), richieste[0])
                coperte = sum(1 for r in richieste if r.stato in ('ACCETTATA', 'COMPLETATA'))
                in_attesa_tg = sum(1 for r in richieste if r.stato == 'INVIATA')
                tot = len(richieste)
                if coperte == tot:
                    sost_names = ", ".join(sorted({f"{r.sostituto.cognome} {r.sostituto.nome}" for r in richieste if r.sostituto}))
                    return format_html(
                        '<span style="color:#16A34A; font-weight:bold;">✅ Sostituito ({})</span> &nbsp;'
                        '<button type="button" class="button" style="background:#475569; color:#fff; border:none; padding:4px 9px; border-radius:4px; font-size:11px; font-weight:bold; cursor:pointer;" onclick="apriModalSelezionaSostituti({})">👥 Dettagli ({}/{})</button>',
                        sost_names or 'OK', aperta.id, coperte, tot
                    )
                elif in_attesa_tg > 0:
                    sost_corr = aperta.sostituto
                    sost_lbl = f"⏳ Attesa TG ({sost_corr.cognome})" if sost_corr else "⏳ Attesa TG"
                    return format_html(
                        '<span style="color:#D97706; font-weight:bold;">{}</span> &nbsp;'
                        '<button type="button" class="button" style="background:#059669; color:#fff; border:none; padding:4px 9px; border-radius:4px; font-size:11px; font-weight:bold; cursor:pointer;" onclick="apriModalSelezionaSostituti({})">🏢 Conferma / Sostituti ({}/{})</button>',
                        sost_lbl, aperta.id, coperte, tot
                    )
                else:
                    return format_html(
                        '<span style="color:#16A34A; font-weight:bold;">✅ Avvallata</span> &nbsp;'
                        '<button type="button" class="button" style="background:#059669; color:#fff; border:none; padding:4px 9px; border-radius:4px; font-size:11px; font-weight:bold; cursor:pointer;" onclick="apriModalSelezionaSostituti({})">👥 Scegli Sostituto ({}/{})</button>',
                        aperta.id, coperte, tot
                    )
            return format_html(
                '<span style="color:#16A34A; font-weight:bold;">✅ Avvallata</span> &nbsp;'
                '<button type="button" class="button" style="background:#0284C7; color:#fff; border:none; padding:3px 8px; border-radius:4px; font-size:11px; font-weight:bold; cursor:pointer;" onclick="validaAssenzaEApriSostituti({})">🔍 Cerca Turni / Sostituti</button>',
                obj.pk
            )
        elif obj.stato_approvazione == 'RIFIUTATA':
            return mark_safe('<span style="color:#DC2626; font-weight:bold;">❌ Rifiutata</span>')
        else:
            return format_html(
                '<button type="button" class="button" style="background:#16A34A; color:white; border:none; font-size:11px; padding:4px 10px; border-radius:4px; font-weight:bold; cursor:pointer;" onclick="validaAssenzaEApriSostituti({})">✅ Valida e Sostituisci</button>',
                obj.pk
            )
    avvallo_action_button.short_description = "Validazione & Sostituzione"

    def changelist_view(self, request, extra_context=None):
        if 'avvalla' in request.GET:
            try:
                assenza_id = int(request.GET['avvalla'])
                from .services import avvalla_assenza_da_amministrazione
                res = avvalla_assenza_da_amministrazione(assenza_id)
                if res.get('ok'):
                    self.message_user(request, f"✅ Assenza ID {assenza_id} validata con successo! ({res.get('num_sostituzioni', 0)} turni da coprire)")
                else:
                    self.message_user(request, f"Errore nella validazione dell'assenza: {res.get('error')}", level=messages.ERROR)
            except Exception as e:
                self.message_user(request, f"Errore: {e}", level=messages.ERROR)
            from django.http import HttpResponseRedirect
            from django.urls import reverse
            return HttpResponseRedirect(reverse('admin:core_assenza_changelist'))
        return super().changelist_view(request, extra_context=extra_context)

    @admin.action(description='✅ Valida assenze selezionate e prepara sostituzioni')
    def avvalla_assenze_action(self, request, queryset):
        from .services import avvalla_assenza_da_amministrazione
        totale = 0
        totale_sost = 0
        for assenza in queryset:
            res = avvalla_assenza_da_amministrazione(assenza.pk)
            if res.get('ok'):
                totale += 1
                totale_sost += res.get('num_sostituzioni', 0)
        self.message_user(request, f"✅ {totale} assenze validate dall'Amministrazione ({totale_sost} richieste di sostituzione pronte).", messages.SUCCESS)

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if obj.stato_approvazione in ('APPROVATA_AMMINISTRAZIONE', 'APPROVATA') or obj.is_processed:
            from .services import avvia_sostituzione_per_assenza
            totale_create = avvia_sostituzione_per_assenza(obj)
            if totale_create > 0:
                self.message_user(request, f"⚡ Assenza validata: create {totale_create} richieste di sostituzione per i turni scoperti.")

    @admin.action(description='🔄 Crea/Aggiorna richieste sostituzione per i turni del periodo')
    def gestisci_sostituti_periodo(self, request, queryset):
        from .services import avvalla_assenza_da_amministrazione
        totale = 0
        for assenza in queryset:
            res = avvalla_assenza_da_amministrazione(assenza.pk)
            if res.get('ok'):
                totale += res.get('num_sostituzioni', 0)
        self.message_user(request, f"✅ Procedura sostituzione aggiornata: {totale} richieste di sostituzione create.", messages.SUCCESS)


# -- Branding Configuration --
admin.site.site_header = "KANDOR ERP  -   Enterprise Resource Planning"
admin.site.site_title = "KANDOR ERP  -   Enterprise Resource Planning"
admin.site.index_title = "Benvenuto in Kandor"


from django.forms.models import BaseInlineFormSet

@admin.register(CorsoFormazione)
class CorsoFormazioneAdmin(KandorBaseAdmin):
    list_display = ('nome', 'durata_anni', 'ordine', 'attivo', 'descrizione')
    list_editable = ('durata_anni', 'ordine', 'attivo')
    fields = ('nome', 'durata_anni', 'ordine', 'attivo', 'descrizione')
    search_fields = ('nome', 'descrizione')
    ordering = ('ordine', 'nome')

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        # Ricalcola la data di scadenza per tutti i dipendenti che hanno già una data di esecuzione per questo corso
        if obj.durata_anni:
            try:
                for cd in CorsoDipendente.objects.filter(corso=obj, data_esecuzione__isnull=False):
                    nuova_scad = calcola_data_scadenza_corso(cd.data_esecuzione, obj.durata_anni)
                    if nuova_scad and cd.data_scadenza != nuova_scad:
                        cd.data_scadenza = nuova_scad
                        cd.save(update_fields=['data_scadenza'])
            except Exception:
                pass
        # Se il corso viene creato/attivato fuori dal popup dell'inline, lo aggiungiamo alla tabella di tutti i dipendenti
        is_popup = ('_popup' in request.POST) or ('_popup' in request.GET)
        if obj.attivo and not is_popup:
            try:
                esistenti_dip_ids = set(
                    CorsoDipendente.objects.filter(corso=obj).values_list('dipendente_id', flat=True)
                )
                nuovi = [
                    CorsoDipendente(dipendente=dip, corso=obj, stato='NON_PREVISTO')
                    for dip in Dipendente.objects.exclude(id__in=esistenti_dip_ids)
                ]
                if nuovi:
                    CorsoDipendente.objects.bulk_create(nuovi, ignore_conflicts=True)
            except Exception:
                pass


class CorsoDipendenteInlineFormSet(BaseInlineFormSet):
    def __init__(self, *args, **kwargs):
        instance = kwargs.get('instance')
        if (instance is None or not instance.pk) and 'initial' not in kwargs:
            ensure_default_corsi_formazione()
            corsi = list(CorsoFormazione.objects.filter(attivo=True).order_by('ordine', 'nome'))
            kwargs['initial'] = [{'corso': c.pk, 'stato': 'NON_PREVISTO'} for c in corsi]
        super().__init__(*args, **kwargs)

    def save_new(self, form, commit=True):
        corso = form.cleaned_data.get('corso')
        if commit and self.instance and self.instance.pk and corso:
            existing = CorsoDipendente.objects.filter(dipendente=self.instance, corso=corso).first()
            if existing:
                existing.stato = form.cleaned_data.get('stato') or existing.stato
                existing.data_esecuzione = form.cleaned_data.get('data_esecuzione')
                existing.data_scadenza = form.cleaned_data.get('data_scadenza')
                existing.note = form.cleaned_data.get('note') or ''
                existing.save()
                form.instance = existing
                return existing
        return super().save_new(form, commit=commit)


class CorsoDipendenteInline(admin.TabularInline):
    model = CorsoDipendente
    formset = CorsoDipendenteInlineFormSet
    fields = ('corso', 'durata_corso_badge', 'stato', 'data_esecuzione', 'data_scadenza', 'stato_scadenza_badge', 'note')
    readonly_fields = ('durata_corso_badge', 'stato_scadenza_badge')
    ordering = ('corso__ordine', 'corso__nome')
    verbose_name = "Corso di Formazione"
    verbose_name_plural = "🎓 Corsi di Formazione (inserendo la Data di Esecuzione la Data di Scadenza viene calcolata in automatico)"

    def get_extra(self, request, obj=None, **kwargs):
        if obj is None or not obj.pk:
            ensure_default_corsi_formazione()
            return CorsoFormazione.objects.filter(attivo=True).count() + 1
        return 1

    @admin.display(description="Durata")
    def durata_corso_badge(self, obj):
        script = (
            "<script>"
            "if(!window._kandorCorsiAutoCalcInit){"
            "window._kandorCorsiAutoCalcInit=true;"
            "function _kandorCalcScadenzaRow(row){"
            "if(!row)return;"
            "var execInput=row.querySelector('input[name$=\"-data_esecuzione\"]');"
            "var scadInput=row.querySelector('input[name$=\"-data_scadenza\"]');"
            "var statoSel=row.querySelector('select[name$=\"-stato\"]');"
            "var corsoSel=row.querySelector('select[name$=\"-corso\"]');"
            "if(!execInput||!scadInput)return;"
            "var val=(execInput.value||'').trim();"
            "if(!val)return;"
            "var durata=0;"
            "var badge=row.querySelector('[data-durata-anni]');"
            "if(corsoSel&&corsoSel.selectedOptions&&corsoSel.selectedOptions.length){"
            "var txt=corsoSel.selectedOptions[0].text||'';"
            "var m=txt.match(/\\((\\d+)\\s*ann[oi]\\)/i);"
            "if(m)durata=parseInt(m[1],10);"
            "}"
            "if(!durata&&badge){durata=parseInt(badge.getAttribute('data-durata-anni')||'0',10);}"
            "if(!durata||durata<=0)return;"
            "var d=null,isIso=false;"
            "var mIt=val.match(/^(\\d{1,2})[\\/\\-](\\d{1,2})[\\/\\-](\\d{4})$/);"
            "var mIso=val.match(/^(\\d{4})-(\\d{2})-(\\d{2})$/);"
            "if(mIt){d=new Date(parseInt(mIt[3],10),parseInt(mIt[2],10)-1,parseInt(mIt[1],10));}"
            "else if(mIso){d=new Date(parseInt(mIso[1],10),parseInt(mIso[2],10)-1,parseInt(mIso[3],10));isIso=true;}"
            "if(!d||isNaN(d.getTime()))return;"
            "var targetYear=d.getFullYear()+durata;"
            "var month=d.getMonth();"
            "var day=d.getDate();"
            "var out=new Date(targetYear,month,day);"
            "if(out.getMonth()!==month){out=new Date(targetYear,month,28);}"
            "var dd=String(out.getDate()).padStart(2,'0');"
            "var mm=String(out.getMonth()+1).padStart(2,'0');"
            "var yyyy=out.getFullYear();"
            "scadInput.value=isIso?(yyyy+'-'+mm+'-'+dd):(dd+'/'+mm+'/'+yyyy);"
            "if(statoSel&&statoSel.value==='NON_PREVISTO'){statoSel.value='FATTO';}"
            "}"
            "document.addEventListener('change',function(e){"
            "if(e.target&&(e.target.name||'').match(/-(data_esecuzione|corso)$/)){_kandorCalcScadenzaRow(e.target.closest('tr'));}"
            "},true);"
            "document.addEventListener('input',function(e){"
            "if(e.target&&(e.target.name||'').match(/-data_esecuzione$/)){_kandorCalcScadenzaRow(e.target.closest('tr'));}"
            "},true);"
            "document.addEventListener('blur',function(e){"
            "if(e.target&&(e.target.name||'').match(/-data_esecuzione$/)){_kandorCalcScadenzaRow(e.target.closest('tr'));}"
            "},true);"
            "document.addEventListener('click',function(e){"
            "if(e.target&&e.target.closest&&e.target.closest('.calendarbox,.datetimeshortcuts')){"
            "setTimeout(function(){document.querySelectorAll('input[name$=\"-data_esecuzione\"]').forEach(function(inp){_kandorCalcScadenzaRow(inp.closest('tr'));});},60);"
            "}"
            "},true);"
            "}"
            "</script>"
        )
        if not obj or not obj.corso_id:
            return mark_safe(f'<span style="color:#64748b;font-size:11px;">Auto da corso</span>{script}')
        anni = obj.corso.durata_anni
        unita = "anno" if anni == 1 else "anni"
        return format_html(
            '<span data-durata-anni="{}" style="background:#EFF6FF;color:#1D4ED8;border:1px solid #BFDBFE;padding:3px 8px;border-radius:6px;font-weight:700;font-size:11px;white-space:nowrap;">'
            '⏱️ {} {}</span>{}',
            anni,
            anni,
            unita,
            mark_safe(script),
        )

    @admin.display(description="Stato Scadenza")
    def stato_scadenza_badge(self, obj):
        if not obj or not obj.pk:
            return "—"
        from django.utils import timezone
        from datetime import timedelta
        today = timezone.now().date()
        threshold = today + timedelta(days=20)
        if obj.data_scadenza:
            if obj.data_scadenza < today:
                return format_html(
                    '<span style="background:#FEE2E2;color:#991B1B;border:1px solid #FECACA;padding:3px 8px;border-radius:6px;font-weight:700;font-size:11px;">'
                    '🔴 SCADUTO ({})</span>',
                    obj.data_scadenza.strftime('%d/%m/%Y')
                )
            elif obj.data_scadenza <= threshold:
                days = (obj.data_scadenza - today).days
                lbl = "Scade OGGI" if days == 0 else f"Scade tra {days} gg"
                return format_html(
                    '<span style="background:#FEF3C7;color:#B45309;border:1px solid #FDE68A;padding:3px 8px;border-radius:6px;font-weight:700;font-size:11px;">'
                    '🟠 {}</span>',
                    lbl
                )
            else:
                return format_html(
                    '<span style="background:#DCFCE7;color:#166534;border:1px solid #BBF7D0;padding:3px 8px;border-radius:6px;font-weight:700;font-size:11px;">'
                    '🟢 Valido (fino al {})</span>',
                    obj.data_scadenza.strftime('%d/%m/%Y')
                )
        if obj.stato == 'DA_FARE':
            return mark_safe(
                '<span style="background:#FEF3C7;color:#B45309;border:1px solid #FDE68A;padding:3px 8px;border-radius:6px;font-weight:700;font-size:11px;">'
                '⏳ Da pianificare</span>'
            )
        if obj.stato == 'FATTO':
            return mark_safe(
                '<span style="background:#DCFCE7;color:#166534;border:1px solid #BBF7D0;padding:3px 8px;border-radius:6px;font-weight:700;font-size:11px;">'
                '✅ Fatto</span>'
            )
        return "—"


class StatoDipendenteDefaultAttiviFilter(admin.SimpleListFilter):
    title = 'stato'
    parameter_name = 'stato'

    def lookups(self, request, model_admin):
        return (
            ('INATTIVO', '🔴 Inattivo / Licenziato'),
            ('MALATTIA', '🤒 In Malattia'),
            ('FERIE', '🏖️ In Ferie'),
            ('TUTTI', '👥 Tutti (inclusi Inattivi)'),
        )

    def choices(self, changelist):
        yield {
            'selected': self.value() is None or self.value() == 'ATTIVO',
            'query_string': changelist.get_query_string(remove=[self.parameter_name]),
            'display': '🟢 Solo Attivi (Predefinito)',
        }
        for lookup, title in self.lookup_choices:
            yield {
                'selected': self.value() == str(lookup),
                'query_string': changelist.get_query_string({self.parameter_name: lookup}),
                'display': title,
            }

    def queryset(self, request, queryset):
        val = self.value()
        if val is None or val == 'ATTIVO':
            return queryset.filter(stato='ATTIVO')
        if val == 'TUTTI':
            return queryset
        if val == 'IN_MALATTIA':
            return queryset.filter(stato='MALATTIA')
        if val == 'IN_FERIE':
            return queryset.filter(stato='FERIE')
        return queryset.filter(stato=val)


def get_webapp_connected_dip_ids():
    """Restituisce l'insieme di ID dei dipendenti che hanno una sessione attiva della Web App."""
    import base64
    import json
    import zlib
    from django.contrib.sessions.models import Session

    connected_ids = set()
    try:
        for raw in Session.objects.values_list('session_data', flat=True):
            if not raw:
                continue
            try:
                b64_part = raw.split(':', 1)[0]
                pad = b64_part + '=' * (-len(b64_part) % 4)
                dec = base64.urlsafe_b64decode(pad)
                if dec.startswith(b'.'):
                    dec = zlib.decompress(dec[1:])
                payload = json.loads(dec.decode('utf-8'))
                dip_id = payload.get('dipendente_app_id')
                if dip_id and (payload.get('dipendente_webapp_auth') or '_auth_user_id' not in payload):
                    connected_ids.add(int(dip_id))
            except Exception:
                continue
    except Exception:
        pass
    return connected_ids


class TelegramDipendenteFilter(admin.SimpleListFilter):
    title = 'Telegram'
    parameter_name = 'has_telegram'

    def lookups(self, request, model_admin):
        return (
            ('si', '✈️ Ha Telegram collegato'),
            ('no', '❌ Senza Telegram'),
        )

    def queryset(self, request, queryset):
        val = self.value()
        if val == 'si':
            return queryset.exclude(telegram_chat_id__isnull=True).exclude(telegram_chat_id='')
        if val == 'no':
            return queryset.filter(Q(telegram_chat_id__isnull=True) | Q(telegram_chat_id=''))
        return queryset


class WhatsAppDipendenteFilter(admin.SimpleListFilter):
    title = 'WhatsApp'
    parameter_name = 'has_whatsapp'

    def lookups(self, request, model_admin):
        return (
            ('si', '💬 Ha WhatsApp (Numero cellulare)'),
            ('attivo_app', '💚 Attivo su Web App / WhatsApp'),
            ('no', '❌ Senza WhatsApp / Telefono'),
        )

    def queryset(self, request, queryset):
        val = self.value()
        if val == 'si':
            return queryset.exclude(telefono__isnull=True).exclude(telefono='')
        if val == 'attivo_app':
            connected_ids = get_webapp_connected_dip_ids()
            return queryset.filter(Q(pk__in=connected_ids) | Q(privacy_accettata=True))
        if val == 'no':
            return queryset.filter(Q(telefono__isnull=True) | Q(telefono=''))
        return queryset


class CanaleComunicazioneFilter(admin.SimpleListFilter):
    title = 'Canale (Telegram / WhatsApp)'
    parameter_name = 'canale_comunicazione'

    def lookups(self, request, model_admin):
        return (
            ('almeno_uno', '📱 Ha Telegram O WhatsApp (Almeno uno)'),
            ('entrambi', '✨ Ha Sia Telegram Che WhatsApp'),
            ('solo_tg', '✈️ Solo Telegram (Senza WhatsApp)'),
            ('solo_wa', '💬 Solo WhatsApp (Senza Telegram)'),
            ('nessuno', '⚠️ Nessun Canale (Né Telegram né WhatsApp)'),
        )

    def queryset(self, request, queryset):
        val = self.value()
        q_has_tg = Q(telegram_chat_id__isnull=False) & ~Q(telegram_chat_id='')
        q_no_tg = Q(telegram_chat_id__isnull=True) | Q(telegram_chat_id='')
        q_has_wa = Q(telefono__isnull=False) & ~Q(telefono='')
        q_no_wa = Q(telefono__isnull=True) | Q(telefono='')

        if val == 'almeno_uno':
            return queryset.filter(q_has_tg | q_has_wa)
        if val == 'entrambi':
            return queryset.filter(q_has_tg & q_has_wa)
        if val == 'solo_tg':
            return queryset.filter(q_has_tg & q_no_wa)
        if val == 'solo_wa':
            return queryset.filter(q_no_tg & q_has_wa)
        if val == 'nessuno':
            return queryset.filter(q_no_tg & q_no_wa)
        return queryset


class TurniFuturiDipendenteFilter(admin.SimpleListFilter):
    title = 'Turni Futuri (da oggi)'
    parameter_name = 'turni_futuri'

    def lookups(self, request, model_admin):
        return (
            ('con', '✅ Con turni futuri (in turno)'),
            ('senza', '❌ Senza turni futuri'),
        )

    def queryset(self, request, queryset):
        val = self.value()
        if not val:
            return queryset
        from .services import get_dipendenti_con_turni_futuri_ids
        dip_ids = get_dipendenti_con_turni_futuri_ids()
        if val == 'con':
            return queryset.filter(id__in=dip_ids)
        elif val == 'senza':
            return queryset.exclude(id__in=dip_ids)
        return queryset


@admin.register(Dipendente)
class DipendenteAdmin(KandorBaseAdmin):
    change_list_template = 'admin/core/dipendente/change_list.html'
    list_display = ('foto_avatar', 'cognome', 'nome', 'stato', 'turni_futuri_badge', 'privacy_badge', 'livello_contrattuale', 'costo_orario_aziendale', 'sostituto_toggle_badge', 'jolly_toggle_badge', 'riceve_notifiche_toggle_badge', 'pin_accesso_badge', 'data_assunzione', 'part_time_display', 'usufruisce_104_display', 'data_ultima_visita_medica', 'data_licenziamento', 'category_protetta_display', 'telegram_chat_id')
    list_editable = ('costo_orario_aziendale',)
    search_fields = ('cognome', 'nome', 'codice_fiscale', 'pin_accesso', 'telegram_chat_id')
    list_filter = (
        StatoDipendenteDefaultAttiviFilter,
        TurniFuturiDipendenteFilter,
        TelegramDipendenteFilter,
        WhatsAppDipendenteFilter,
        CanaleComunicazioneFilter,
        'privacy_accettata',
        'is_jolly',
        'livello_contrattuale',
        'riceve_notifiche_messaggi',
        'usufruisce_104',
        'is_part_time',
        'tipo_part_time',
        'is_sostituto',
        'qualifiche',
    )
    filter_horizontal = ('qualifiche',)
    inlines = [CorsoDipendenteInline]
    actions = ['send_telegram_message_action', 'rigenera_pin_action', 'abilita_notifiche_messaggi_action', 'disabilita_notifiche_messaggi_action', 'imposta_jolly_action', 'rimuovi_jolly_action', 'esporta_excel_action']
    readonly_fields = ('anteprima_foto_telegram', 'condivisione_whatsapp_box', 'privacy_accettata_il', 'privacy_versione', 'privacy_ip')
    fieldsets = (
        ('Dati Anagrafici & Accesso App', {
            'fields': (
                ('nome', 'cognome', 'anteprima_foto_telegram'),
                ('codice_fiscale', 'pin_accesso', 'condivisione_whatsapp_box'),
                'data_nascita',
                'indirizzo_residenza',
                'email',
                'telefono',
            )
        }),
        ('Stato', {
            'fields': ('stato',)
        }),
        ('Dati Contrattuali & Costo Orario Industriale', {
            'fields': (
                ('livello_contrattuale', 'costo_orario_aziendale'),
                'categoria_protetta', 'usufruisce_104', 'file_contratto',
                'data_assunzione', 'data_licenziamento',
                'is_part_time', 'tipo_part_time', 'ore_settimanali_part_time',
                'data_ultima_visita_medica',
            ),
            'description': 'Inserire il Livello Contrattuale e il Costo Orario Aziendale pieno (Lordo + TFR + INAIL/INPS) per il calcolo reale del MOL per Cantiere.',
        }),
        ('Ruoli Operativi: Sostituto & Jolly (Indipendenti)', {
            'fields': (
                ('is_sostituto', 'is_jolly'),
                'riceve_notifiche_messaggi',
                'qualifiche',
            ),
            'description': 'Essere Sostituto (disponibile per coprire turni in caso di assenze) ed essere Jolly sono due opzioni distinte e totalmente indipendenti.',
        }),
        ('Integrazione Telegram & Foto', {
            'fields': ('telegram_chat_id', 'foto_profilo_url', 'foto', 'foto_url'),
            'classes': ('collapse',)
        }),
        ('Privacy & Consensi GDPR', {
            'fields': (
                ('privacy_accettata', 'privacy_versione'),
                ('privacy_accettata_il', 'privacy_ip'),
            ),
            'description': 'Tracciamento dell’accettazione una tantum dell’Informativa Privacy nella Web App Dipendenti. Deselezionare "Informativa Privacy Accettata" solo se si desidera richiedere una nuova accettazione.',
        }),
    )

    def get_urls(self):
        from django.urls import path
        urls = super().get_urls()
        custom_urls = [
            path(
                'export-excel/',
                self.admin_site.admin_view(self.export_excel_view),
                name='core_dipendente_export_excel',
            ),
            path(
                'toggle-sostituto/<int:dip_id>/',
                self.admin_site.admin_view(self.toggle_sostituto_view),
                name='core_dipendente_toggle_sostituto',
            ),
            path(
                'toggle-jolly/<int:dip_id>/',
                self.admin_site.admin_view(self.toggle_jolly_view),
                name='core_dipendente_toggle_jolly',
            ),
            path(
                'toggle-riceve-notifiche/<int:dip_id>/',
                self.admin_site.admin_view(self.toggle_riceve_notifiche_view),
                name='core_dipendente_toggle_riceve_notifiche',
            ),
        ]
        return custom_urls + urls

    def export_excel_view(self, request):
        """
        Esporta l'elenco dei dipendenti attualmente filtrato dall'utente in ChangeList
        (rispetta ricerca di testo, filtri laterali e ordinamento attivi).
        """
        cl = self.get_changelist_instance(request)
        queryset = cl.get_queryset(request).prefetch_related('qualifiche')
        return self._generate_dipendenti_excel_response(queryset)

    def _generate_dipendenti_excel_response(self, queryset):
        from django.http import HttpResponse
        from django.utils import timezone
        from .utils_import import export_dipendenti_to_excel

        output = export_dipendenti_to_excel(queryset)
        now_str = timezone.now().strftime('%Y%m%d_%H%M')
        filename = f"elenco_dipendenti_{now_str}.xlsx"
        response = HttpResponse(
            output.getvalue(),
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response

    def toggle_sostituto_view(self, request, dip_id):
        from django.http import JsonResponse
        dip = Dipendente.objects.filter(pk=dip_id).first()
        if not dip:
            return JsonResponse({'ok': False, 'error': 'Dipendente non trovato'}, status=404)
        val_raw = request.GET.get('val') or request.POST.get('val')
        if val_raw is not None:
            new_val = str(val_raw).lower() in ('1', 'true', 'yes', 'on')
        else:
            new_val = not dip.is_sostituto
        Dipendente.objects.filter(pk=dip.pk).update(is_sostituto=new_val)
        return JsonResponse({'ok': True, 'id': dip.pk, 'is_sostituto': new_val})

    def toggle_jolly_view(self, request, dip_id):
        from django.http import JsonResponse
        dip = Dipendente.objects.filter(pk=dip_id).first()
        if not dip:
            return JsonResponse({'ok': False, 'error': 'Dipendente non trovato'}, status=404)
        val_raw = request.GET.get('val') or request.POST.get('val')
        if val_raw is not None:
            new_val = str(val_raw).lower() in ('1', 'true', 'yes', 'on')
        else:
            new_val = not dip.is_jolly
        Dipendente.objects.filter(pk=dip.pk).update(is_jolly=new_val)
        return JsonResponse({'ok': True, 'id': dip.pk, 'is_jolly': new_val})

    def toggle_riceve_notifiche_view(self, request, dip_id):
        from django.http import JsonResponse
        dip = Dipendente.objects.filter(pk=dip_id).first()
        if not dip:
            return JsonResponse({'ok': False, 'error': 'Dipendente non trovato'}, status=404)
        val_raw = request.GET.get('val') or request.POST.get('val')
        if val_raw is not None:
            new_val = str(val_raw).lower() in ('1', 'true', 'yes', 'on')
        else:
            new_val = not dip.riceve_notifiche_messaggi
        Dipendente.objects.filter(pk=dip.pk).update(riceve_notifiche_messaggi=new_val)
        return JsonResponse({'ok': True, 'id': dip.pk, 'riceve_notifiche_messaggi': new_val})

    @admin.action(description='🔔 Abilita "Riceve notifiche messaggi (Solo Responsabili)" sui selezionati')
    def abilita_notifiche_messaggi_action(self, request, queryset):
        updated = queryset.update(riceve_notifiche_messaggi=True)
        self.message_user(request, f'✅ Flag "Riceve notifiche messaggi (Solo Responsabili)" abilitato per {updated} dipendenti.', messages.SUCCESS)

    @admin.action(description='🔕 Disabilita "Riceve notifiche messaggi (Solo Responsabili)" sui selezionati')
    def disabilita_notifiche_messaggi_action(self, request, queryset):
        updated = queryset.update(riceve_notifiche_messaggi=False)
        self.message_user(request, f'🔕 Flag "Riceve notifiche messaggi (Solo Responsabili)" disabilitato per {updated} dipendenti.', messages.SUCCESS)

    @admin.action(description='🃏 Imposta come Jolly sui dipendenti selezionati')
    def imposta_jolly_action(self, request, queryset):
        updated = queryset.update(is_jolly=True)
        self.message_user(request, f'✅ Flag "Jolly" abilitato per {updated} dipendenti.', messages.SUCCESS)

    @admin.action(description='🚫 Rimuovi flag Jolly sui dipendenti selezionati')
    def rimuovi_jolly_action(self, request, queryset):
        updated = queryset.update(is_jolly=False)
        self.message_user(request, f'🚫 Flag "Jolly" rimosso per {updated} dipendenti.', messages.SUCCESS)

    @admin.action(description='📥 Esporta in Excel i dipendenti selezionati')
    def esporta_excel_action(self, request, queryset):
        return self._generate_dipendenti_excel_response(queryset.prefetch_related('qualifiche'))

    @admin.display(description='RIC.NOT.', ordering='riceve_notifiche_messaggi')
    def riceve_notifiche_toggle_badge(self, obj):
        checked_attr = 'checked' if obj.riceve_notifiche_messaggi else ''
        bg = '#DBEAFE' if obj.riceve_notifiche_messaggi else '#F1F5F9'
        fg = '#1E40AF' if obj.riceve_notifiche_messaggi else '#64748B'
        border = '#93C5FD' if obj.riceve_notifiche_messaggi else '#CBD5E1'
        lbl = 'Sì' if obj.riceve_notifiche_messaggi else 'No'
        js_call = (
            "var cb=this; var wrap=cb.closest('label'); var sp=wrap.querySelector('.notif-lbl');"
            "cb.disabled=true; sp.textContent='⏳...';"
            "fetch('/admin/core/dipendente/toggle-riceve-notifiche/' + cb.getAttribute('data-dip-id') + '/?val=' + (cb.checked ? '1' : '0'), {credentials:'same-origin'})"
            ".then(function(r){return r.json();})"
            ".then(function(d){"
            "  cb.disabled=false;"
            "  if(d && d.ok){"
            "    wrap.style.background = d.riceve_notifiche_messaggi ? '#DBEAFE' : '#F1F5F9';"
            "    wrap.style.color = d.riceve_notifiche_messaggi ? '#1E40AF' : '#64748B';"
            "    wrap.style.borderColor = d.riceve_notifiche_messaggi ? '#93C5FD' : '#CBD5E1';"
            "    sp.textContent = '✓';"
            "    setTimeout(function(){ sp.textContent = d.riceve_notifiche_messaggi ? 'Sì' : 'No'; }, 900);"
            "  } else { cb.checked = !cb.checked; sp.textContent = 'Errore'; }"
            "}).catch(function(){ cb.disabled=false; cb.checked = !cb.checked; sp.textContent='Errore'; });"
        )
        return format_html(
            '<label style="display:inline-flex; align-items:center; gap:6px; padding:3px 9px; border-radius:6px; border:1px solid {}; background:{}; color:{}; font-size:11.5px; font-weight:700; cursor:pointer; user-select:none; white-space:nowrap;" title="Spunta o rimuovi per abilitare/disabilitare Riceve notifiche messaggi (Solo Responsabili) — salvataggio automatico">'
            '<input type="checkbox" data-dip-id="{}" {} onchange="{}" style="cursor:pointer; width:14px; height:14px; margin:0; accent-color:#2563EB;" />'
            '<span class="notif-lbl">{}</span>'
            '</label>',
            border,
            bg,
            fg,
            obj.pk,
            checked_attr,
            js_call,
            lbl,
        )

    @admin.display(description='🔄 Sostituto', ordering='is_sostituto')
    def sostituto_toggle_badge(self, obj):
        checked_attr = 'checked' if obj.is_sostituto else ''
        bg = '#DCFCE7' if obj.is_sostituto else '#F1F5F9'
        fg = '#166534' if obj.is_sostituto else '#64748B'
        border = '#86EFAC' if obj.is_sostituto else '#CBD5E1'
        lbl = 'Disponibile' if obj.is_sostituto else 'No'
        js_call = (
            "var cb=this; var wrap=cb.closest('label'); var sp=wrap.querySelector('.sost-lbl');"
            "cb.disabled=true; sp.textContent='⏳...';"
            "fetch('/admin/core/dipendente/toggle-sostituto/' + cb.getAttribute('data-dip-id') + '/?val=' + (cb.checked ? '1' : '0'), {credentials:'same-origin'})"
            ".then(function(r){return r.json();})"
            ".then(function(d){"
            "  cb.disabled=false;"
            "  if(d && d.ok){"
            "    wrap.style.background = d.is_sostituto ? '#DCFCE7' : '#F1F5F9';"
            "    wrap.style.color = d.is_sostituto ? '#166534' : '#64748B';"
            "    wrap.style.borderColor = d.is_sostituto ? '#86EFAC' : '#CBD5E1';"
            "    sp.textContent = '✓ Salvato';"
            "    setTimeout(function(){ sp.textContent = d.is_sostituto ? 'Disponibile' : 'No'; }, 900);"
            "  } else { cb.checked = !cb.checked; sp.textContent = 'Errore'; }"
            "}).catch(function(){ cb.disabled=false; cb.checked = !cb.checked; sp.textContent='Errore'; });"
        )
        return format_html(
            '<label style="display:inline-flex; align-items:center; gap:6px; padding:3px 9px; border-radius:6px; border:1px solid {}; background:{}; color:{}; font-size:11.5px; font-weight:700; cursor:pointer; user-select:none; white-space:nowrap;" title="Spunta o rimuovi per attivare/disattivare la disponibilità come Sostituto (salvataggio automatico)">'
            '<input type="checkbox" data-dip-id="{}" {} onchange="{}" style="cursor:pointer; width:14px; height:14px; margin:0; accent-color:#16A34A;" />'
            '<span class="sost-lbl">{}</span>'
            '</label>',
            border,
            bg,
            fg,
            obj.pk,
            checked_attr,
            js_call,
            lbl,
        )

    @admin.display(description='🃏 Jolly', ordering='is_jolly')
    def jolly_toggle_badge(self, obj):
        checked_attr = 'checked' if obj.is_jolly else ''
        bg = '#FEF3C7' if obj.is_jolly else '#F1F5F9'
        fg = '#B45309' if obj.is_jolly else '#64748B'
        border = '#FCD34D' if obj.is_jolly else '#CBD5E1'
        lbl = 'Jolly' if obj.is_jolly else 'No'
        js_call = (
            "var cb=this; var wrap=cb.closest('label'); var sp=wrap.querySelector('.jolly-lbl');"
            "cb.disabled=true; sp.textContent='⏳...';"
            "fetch('/admin/core/dipendente/toggle-jolly/' + cb.getAttribute('data-dip-id') + '/?val=' + (cb.checked ? '1' : '0'), {credentials:'same-origin'})"
            ".then(function(r){return r.json();})"
            ".then(function(d){"
            "  cb.disabled=false;"
            "  if(d && d.ok){"
            "    wrap.style.background = d.is_jolly ? '#FEF3C7' : '#F1F5F9';"
            "    wrap.style.color = d.is_jolly ? '#B45309' : '#64748B';"
            "    wrap.style.borderColor = d.is_jolly ? '#FCD34D' : '#CBD5E1';"
            "    sp.textContent = '✓ Salvato';"
            "    setTimeout(function(){ sp.textContent = d.is_jolly ? 'Jolly' : 'No'; }, 900);"
            "  } else { cb.checked = !cb.checked; sp.textContent = 'Errore'; }"
            "}).catch(function(){ cb.disabled=false; cb.checked = !cb.checked; sp.textContent='Errore'; });"
        )
        return format_html(
            '<label style="display:inline-flex; align-items:center; gap:6px; padding:3px 9px; border-radius:6px; border:1px solid {}; background:{}; color:{}; font-size:11.5px; font-weight:700; cursor:pointer; user-select:none; white-space:nowrap;" title="Spunta o rimuovi per contrassegnare come Jolly (salvataggio automatico)">'
            '<input type="checkbox" data-dip-id="{}" {} onchange="{}" style="cursor:pointer; width:14px; height:14px; margin:0; accent-color:#D97706;" />'
            '<span class="jolly-lbl">{}</span>'
            '</label>',
            border,
            bg,
            fg,
            obj.pk,
            checked_attr,
            js_call,
            lbl,
        )

    @admin.display(description='Privacy')
    def privacy_badge(self, obj):
        if obj.privacy_accettata:
            dt_str = obj.privacy_accettata_il.strftime('%d/%m/%Y %H:%M') if obj.privacy_accettata_il else ''
            ver = obj.privacy_versione or '1.0'
            title = f"Accettata v{ver} il {dt_str}" + (f" (IP {obj.privacy_ip})" if obj.privacy_ip else "")
            return format_html(
                '<span title="{}" style="display:inline-block; padding:2px 8px; border-radius:6px; background:#DCFCE7; color:#166534; border:1px solid #86EFAC; font-size:11px; font-weight:700; white-space:nowrap;">✅ v{}</span>',
                title,
                ver,
            )
        return mark_safe(
            '<span title="Informativa privacy non ancora accettata" style="display:inline-block; padding:2px 8px; border-radius:6px; background:#FEF3C7; color:#92400E; border:1px solid #FDE68A; font-size:11px; font-weight:700; white-space:nowrap;">⏳ In attesa</span>'
        )

    def _build_whatsapp_invite_data(self, obj):
        import os
        import random
        import re
        from urllib.parse import quote

        if not obj.pin_accesso or len(obj.pin_accesso.strip()) != 4:
            obj.pin_accesso = f"{random.randint(1000, 9999)}"
            if obj.pk:
                Dipendente.objects.filter(pk=obj.pk).update(pin_accesso=obj.pin_accesso)

        cf = (obj.codice_fiscale or '').strip().upper()
        pin = (obj.pin_accesso or '').strip()
        base_url = os.environ.get('RENDER_EXTERNAL_URL', 'https://kandor.187.126.30.207.sslip.io').rstrip('/')
        direct_url = f"{base_url}/app/login/?cf={quote(cf)}&pin={quote(pin)}"
        manual_url = f"{base_url}/app/"

        raw_phone = re.sub(r'\D', '', obj.telefono or '')
        if raw_phone.startswith('00'):
            raw_phone = raw_phone[2:]
        if len(raw_phone) in (9, 10) and raw_phone.startswith('3'):
            raw_phone = '39' + raw_phone

        msg = (
            f"Ciao {obj.nome}! 👋\n"
            f"Ecco il tuo accesso personale all'App Turni e Ore *Kandor*:\n\n"
            f"👉 *Entra subito con un clic (senza password):*\n"
            f"{direct_url}\n\n"
            f"📌 *Credenziali personali (se richieste):*\n"
            f"• Sito: {manual_url}\n"
            f"• Codice Fiscale: *{cf}*\n"
            f"• PIN: *{pin}*"
        )
        encoded_msg = quote(msg)
        wa_url = f"https://wa.me/{raw_phone}?text={encoded_msg}" if raw_phone else f"https://wa.me/?text={encoded_msg}"
        return {
            'cf': cf,
            'pin': pin,
            'direct_url': direct_url,
            'manual_url': manual_url,
            'raw_phone': raw_phone,
            'msg': msg,
            'wa_url': wa_url,
        }

    def _get_webapp_connected_dip_ids(self):
        return get_webapp_connected_dip_ids()

    def changelist_view(self, request, extra_context=None):
        self._cached_webapp_dip_ids = self._get_webapp_connected_dip_ids()
        from .services import get_dipendenti_con_turni_futuri_ids
        self._cached_turni_futuri_dip_ids = get_dipendenti_con_turni_futuri_ids()
        extra_context = dict(extra_context or {})
        extra_context.setdefault('title', 'Elenco Dipendenti')
        return super().changelist_view(request, extra_context=extra_context)

    @admin.display(description='Turni Futuri', ordering='stato')
    def turni_futuri_badge(self, obj):
        ids = getattr(self, '_cached_turni_futuri_dip_ids', None)
        if ids is None:
            from .services import get_dipendenti_con_turni_futuri_ids
            ids = get_dipendenti_con_turni_futuri_ids()
            self._cached_turni_futuri_dip_ids = ids

        if obj.pk in ids:
            return mark_safe(
                '<span style="display:inline-flex; align-items:center; gap:3px; padding:2px 7px; border-radius:5px; background:#DCFCE7; color:#166534; border:1px solid #86EFAC; font-weight:800; font-size:11px; white-space:nowrap;" title="✅ Assegnato a uno o più turni di lavoro da oggi in avanti">&#10003; In Turno</span>'
            )
        return mark_safe(
            '<span style="display:inline-flex; align-items:center; gap:3px; padding:2px 7px; border-radius:5px; background:#FEE2E2; color:#991B1B; border:1px solid #FCA5A5; font-weight:700; font-size:11px; white-space:nowrap;" title="⚠️ Nessun turno programmato per questo dipendente da oggi in avanti">&#10007; Nessuno</span>'
        )

    @admin.display(description='🔑 PIN & App', ordering='pin_accesso')
    def pin_accesso_badge(self, obj):
        data = self._build_whatsapp_invite_data(obj)
        webapp_ids = getattr(self, '_cached_webapp_dip_ids', None)
        if webapp_ids is None:
            webapp_ids = self._get_webapp_connected_dip_ids()
            self._cached_webapp_dip_ids = webapp_ids

        has_tg = bool(obj.telegram_chat_id and str(obj.telegram_chat_id).strip())
        has_wa = bool(obj.pk and obj.pk in webapp_ids)

        if has_tg:
            tg_badge = format_html(
                '<span style="background:#E0F2FE; color:#0369A1; border:1px solid #7DD3FC; padding:2px 6px; border-radius:5px; font-size:10.5px; font-weight:800; white-space:nowrap;" title="✅ Collegato a Telegram (Chat ID: {})">✈️ TG ✓</span>',
                obj.telegram_chat_id,
            )
        else:
            tg_badge = mark_safe(
                '<span style="background:#F1F5F9; color:#94A3B8; border:1px dashed #CBD5E1; padding:2px 6px; border-radius:5px; font-size:10.5px; font-weight:600; white-space:nowrap; opacity:0.75;" title="❌ Non collegato a Telegram">✈️ TG</span>'
            )

        if has_wa:
            wa_status_badge = mark_safe(
                '<span style="background:#DCFCE7; color:#15803D; border:1px solid #86EFAC; padding:2px 6px; border-radius:5px; font-size:10.5px; font-weight:800; white-space:nowrap;" title="✅ Collegato e attivo sull\'App WhatsApp (Web App)">💚 WA ✓</span>'
            )
        else:
            wa_status_badge = mark_safe(
                '<span style="background:#F1F5F9; color:#94A3B8; border:1px dashed #CBD5E1; padding:2px 6px; border-radius:5px; font-size:10.5px; font-weight:600; white-space:nowrap; opacity:0.75;" title="❌ Non ha ancora effettuato l\'accesso all\'App WhatsApp">💬 WA</span>'
            )

        wa_title = (
            f"Invia Link e PIN su WhatsApp al numero +{data['raw_phone']}"
            if data['raw_phone']
            else "Invia Link e PIN su WhatsApp (scegli il contatto su WhatsApp)"
        )
        return format_html(
            '<div style="display:inline-flex; align-items:center; gap:5px; flex-wrap:nowrap;">'
            '{}'
            '{}'
            '<span style="font-family:monospace; background:#FFF7ED; color:#C2410C; border:1px solid #FDBA74; padding:2px 7px; border-radius:6px; font-weight:800; font-size:12px; letter-spacing:1px;" title="Codice Fiscale: {} — PIN Web App: {}">{}</span>'
            '<a href="{}" target="_blank" rel="noopener" style="background:#16A34A; color:#FFF; padding:2px 7px; border-radius:5px; font-size:10.5px; font-weight:700; text-decoration:none; white-space:nowrap;" title="{}">💬 Invia</a>'
            '<button type="button" data-msg="{}" onclick="navigator.clipboard.writeText(this.getAttribute(\'data-msg\')); var b=this; var old=b.innerHTML; b.innerHTML=\'✅\'; setTimeout(function(){{b.innerHTML=old;}}, 1500);" style="background:#EFF6FF; color:#1D4ED8; border:1px solid #BFDBFE; padding:2px 6px; border-radius:5px; font-size:10.5px; font-weight:700; cursor:pointer;" title="Copia messaggio di invito con Link diretto e PIN">📋</button>'
            '<a href="/app/?preview_dip_id={}" target="_blank" style="background:#0F172A; color:#FFF; padding:2px 6px; border-radius:5px; font-size:10.5px; font-weight:700; text-decoration:none; white-space:nowrap;" title="Apri anteprima Web App di {}">📲 App</a>'
            '</div>',
            tg_badge,
            wa_status_badge,
            data['cf'],
            data['pin'],
            data['pin'],
            data['wa_url'],
            wa_title,
            data['msg'],
            obj.pk,
            obj.cognome,
        )

    @admin.display(description='📲 Condividi Accesso App (WhatsApp)')
    def condivisione_whatsapp_box(self, obj):
        if not obj or not obj.pk:
            return "Salva prima la scheda del dipendente per generare il link diretto e l'invito WhatsApp."
        data = self._build_whatsapp_invite_data(obj)
        phone_badge = (
            f"Numero: +{data['raw_phone']}"
            if data['raw_phone']
            else "Nessun telefono salvato (potrai scegliere il contatto direttamente su WhatsApp)"
        )
        return format_html(
            '<div style="display:flex; flex-direction:column; gap:8px; background:#F8FAFC; border:1px solid #CBD5E1; border-radius:10px; padding:10px 14px; max-width:520px;">'
            '  <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">'
            '    <a href="{}" target="_blank" rel="noopener" style="background:#16A34A; color:#FFF; padding:6px 12px; border-radius:7px; font-size:12px; font-weight:700; text-decoration:none; display:inline-flex; align-items:center; gap:5px;">💬 Invia Link &amp; PIN su WhatsApp</a>'
            '    <button type="button" data-msg="{}" onclick="navigator.clipboard.writeText(this.getAttribute(\'data-msg\')); var b=this; var old=b.innerHTML; b.innerHTML=\'✅ Messaggio Copiato!\'; setTimeout(function(){{b.innerHTML=old;}}, 1800);" style="background:#EFF6FF; color:#1D4ED8; border:1px solid #BFDBFE; padding:6px 10px; border-radius:7px; font-size:12px; font-weight:700; cursor:pointer;">📋 Copia Invito</button>'
            '    <a href="{}" target="_blank" rel="noopener" style="background:#0F172A; color:#FFF; padding:6px 10px; border-radius:7px; font-size:12px; font-weight:700; text-decoration:none;">🔗 Link Auto-Login</a>'
            '  </div>'
            '  <div style="font-size:11px; color:#475569;">{} — Tocca <strong>💬 Invia Link &amp; PIN su WhatsApp</strong> per inviare il link con accesso automatico a 1 clic.</div>'
            '</div>',
            data['wa_url'],
            data['msg'],
            data['direct_url'],
            phone_badge,
        )

    @admin.action(description='🔑 Rigenera PIN 4 cifre (Web App Dipendenti)')
    def rigenera_pin_action(self, request, queryset):
        import random
        count = 0
        for dip in queryset:
            dip.pin_accesso = f"{random.randint(1000, 9999)}"
            dip.save(update_fields=['pin_accesso'])
            count += 1
        self.message_user(request, f"🔑 PIN Web App rigenerato per {count} dipendenti.", messages.SUCCESS)

    def changeform_view(self, request, object_id=None, form_url='', extra_context=None):
        if object_id and request.method == 'GET':
            dip = Dipendente.objects.filter(pk=object_id).first()
            if dip:
                ensure_corsi_per_dipendente(dip)
        if object_id is None and request.method == 'POST':
            cf_post = (request.POST.get('codice_fiscale') or '').strip().upper()
            if cf_post:
                from django.db import transaction
                existing_dip = Dipendente.objects.filter(codice_fiscale__iexact=cf_post).first()
                if existing_dip and not existing_dip.timetracks.exists() and not existing_dip.assenze.exists():
                    with transaction.atomic():
                        sid = transaction.savepoint()
                        existing_dip.delete()
                        resp = super().changeform_view(request, object_id, form_url, extra_context)
                        if getattr(resp, 'status_code', 200) == 302:
                            transaction.savepoint_commit(sid)
                        else:
                            transaction.savepoint_rollback(sid)
                        return resp
        return super().changeform_view(request, object_id, form_url, extra_context)

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        if form.instance and form.instance.pk:
            ensure_corsi_per_dipendente(form.instance)

    @admin.display(description='Legge 104', boolean=True)
    def usufruisce_104_display(self, obj):
        return obj.usufruisce_104

    @admin.display(description='Contratto')
    def part_time_display(self, obj):
        if not obj.is_part_time:
            return "Full-Time"
        tipo = obj.get_tipo_part_time_display() or obj.tipo_part_time
        return f"Part-Time ({tipo})" if tipo else "Part-Time"

    def _get_photo_url(self, obj):
        if not obj:
            return None
        # 1. File caricato locale (ImageField)
        if obj.foto and hasattr(obj.foto, 'url') and obj.foto.url:
            try:
                return obj.foto.url
            except Exception:
                pass
        # 2. URL Supabase o permanente
        if obj.foto_url:
            return obj.foto_url
        # 3. URL profilo Telegram/Supabase
        if obj.foto_profilo_url:
            return obj.foto_profilo_url
        return None

    def anteprima_foto_telegram(self, obj):
        from django.utils.html import format_html
        from django.utils.safestring import mark_safe
        
        img_url = self._get_photo_url(obj)

        if img_url:
            return format_html(
                '<div style="display:inline-flex; align-items:center; gap:12px; border: 1.5px solid #CBD5E1; border-radius: 12px; padding: 8px 12px; background: #FFFFFF; box-shadow: 0 2px 8px rgba(0,0,0,0.06);">'
                '  <img src="{}" style="width: 72px; height: 72px; object-fit: cover; border-radius: 10px; border: 2px solid #FF6F00;" alt="Foto Telegram" />'
                '  <div style="display:flex; flex-direction:column;">'
                '    <span style="font-size: 11px; font-weight: 700; color: #0F172A; text-transform: uppercase; letter-spacing: 0.5px;">Foto Telegram</span>'
                '    <span style="font-size: 11px; color: #16A34A; font-weight: 600; margin-top: 2px;">✓ Inviata dal Bot</span>'
                '    <a href="{}" target="_blank" style="font-size: 10px; color: #2563EB; text-decoration: underline; margin-top: 4px;">Apri originale ↗</a>'
                '  </div>'
                '</div>',
                img_url, img_url
            )
        return mark_safe(
            '<div style="display:inline-flex; align-items:center; gap:10px; border: 1.5px dashed #CBD5E1; border-radius: 12px; padding: 10px 14px; background: #F8FAFC; color: #64748B;">'
            '  <span style="font-size: 20px;">📸</span>'
            '  <div style="display:flex; flex-direction:column;">'
            '    <span style="font-size: 11px; font-weight: 600; color: #475569;">Foto Telegram Non Presente</span>'
            '    <span style="font-size: 10px; color: #94A3B8;">Il dipendente non ha inviato una foto via bot</span>'
            '  </div>'
            '</div>'
        )
    anteprima_foto_telegram.short_description = 'Foto Telegram'
    
    def foto_avatar(self, obj):
        from django.utils.html import format_html
        img_url = self._get_photo_url(obj)
        if img_url:
            return format_html(
                '<img src="{}" style="width:36px;height:36px;border-radius:50%;object-fit:cover;border:2px solid #ff6f00;" />',
                img_url
            )
        initials = (obj.nome[0] if obj.nome else '') + (obj.cognome[0] if obj.cognome else '')
        return format_html(
            '<div style="width:36px;height:36px;border-radius:50%;background:#ff6f00;color:#fff;'
            'display:flex;align-items:center;justify-content:center;font-weight:bold;font-size:13px;'
            'line-height:1;">{}</div>',
            initials.upper()
        )
    foto_avatar.short_description = '📸'
    foto_avatar.allow_tags = True

    def category_protetta_display(self, obj):
        return obj.categoria_protetta
    category_protetta_display.boolean = True
    category_protetta_display.short_description = "Protetta"

    @admin.action(description='💬 Invia Messaggio Telegram')
    def send_telegram_message_action(self, request, queryset):
        # Check if confirmed
        if 'apply' in request.POST:
            from core.utils_kandor_chat import prepare_uploaded_attachments, send_and_record_telegram_to_employee
            message = (request.POST.get('message_text') or '').strip()
            uploaded_files = request.FILES.getlist('attachments')
            attachments = prepare_uploaded_attachments(uploaded_files)
            count_success = 0
            count_fail = 0
            
            for emp in queryset:
                if emp.telegram_chat_id:
                    if send_and_record_telegram_to_employee(emp, text=message, attachments=attachments):
                        count_success += 1
                    else:
                        count_fail += 1
                else:
                    count_fail += 1 # Or count as ignored
            
            self.message_user(request, f"Messaggio inviato a {count_success} dipendenti. ({count_fail} falliti o senza ID)")
            return None # Return None to go back to changelist

        # Render intermediate page
        from django.shortcuts import render
        return render(request, 'admin/core/dipendente/send_message.html', {
            'employees': queryset,
            'selected_ids': request.POST.getlist(admin.helpers.ACTION_CHECKBOX_NAME)
        })

    def _safe_delete_or_terminate_dipendente(self, obj, today):
        """
        Se il dipendente ha storico passato (ore lavorate, assenze o cedolini),
        evita la cancellazione fisica (che farebbe perdere i cedolini passati)
        e lo imposta come INATTIVO (licenziato) cancellando solo i turni da oggi in poi.
        """
        from .models import TimeTracking, Assenza, ModificaCedolino
        from .signals import gestisci_licenziamento_dipendente

        cutoff = obj.data_licenziamento or today
        gestisci_licenziamento_dipendente(obj, cutoff_date=cutoff)

        has_past_history = (
            TimeTracking.objects.filter(dipendente=obj, assegnazione__turno__data__lt=cutoff).exists()
            or Assenza.objects.filter(dipendente=obj, data_inizio__lt=cutoff).exists()
            or ModificaCedolino.objects.filter(dipendente=obj).exists()
        )
        if has_past_history:
            obj.stato = 'INATTIVO'
            if not obj.data_licenziamento:
                obj.data_licenziamento = today
            obj.save()
            return False  # Convertito in licenziamento/inattivazione per preservare lo storico
        else:
            obj.delete()
            return True

    def delete_model(self, request, obj):
        from django.utils import timezone
        today = timezone.now().date()
        deleted = self._safe_delete_or_terminate_dipendente(obj, today)
        if not deleted:
            self.message_user(
                request,
                f"ℹ️ Il dipendente {obj} possiede ore/cedolini storici: è stato impostato come INATTIVO (licenziato in data {obj.data_licenziamento.strftime('%d/%m/%Y')}), "
                f"rimuovendo tutti i turni futuri ma preservando lo storico passato per i cedolini.",
                messages.WARNING,
            )

    def delete_queryset(self, request, queryset):
        from django.utils import timezone
        today = timezone.now().date()
        preserved = 0
        deleted = 0
        for obj in queryset:
            if self._safe_delete_or_terminate_dipendente(obj, today):
                deleted += 1
            else:
                preserved += 1
        if preserved:
            self.message_user(
                request,
                f"ℹ️ {preserved} dipendente/i con storico ore/cedolini impostato/i come INATTIVO (turni futuri rimossi, storico passato preservato).",
                messages.WARNING,
            )


class ProgrammazioneRicorrenteForm(forms.ModelForm):
    durata = forms.CharField(
        label="Durata ore:min (es. 1:34 o 8)",
        help_text="Durata in ore:minuti (es. 1:34 per 1h e 34m, oppure 7:30, 8:00, 45m).",
        widget=forms.TextInput(attrs={
            'placeholder': 'es. 1:34 o 8',
            'style': 'max-width: 140px; font-weight: bold;'
        })
    )

    class Meta:
        model = ProgrammazioneRicorrente
        fields = '__all__'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance and self.instance.pk and self.instance.durata is not None:
            from .utils_ore import format_ore_hhmm
            self.initial['durata'] = format_ore_hhmm(self.instance.durata)

    def clean_durata(self):
        val = self.cleaned_data.get('durata')
        if val is None or str(val).strip() == '':
            return None
        from .utils_ore import parse_ore_input
        dec = parse_ore_input(val)
        if dec is None or dec <= 0:
            raise forms.ValidationError("Inserisci una durata valida in formato HH:MM (es. 1:34) o ore (es. 8).")
        return dec


class ProgrammazioneInline(admin.StackedInline):
    model = ProgrammazioneRicorrente
    form = ProgrammazioneRicorrenteForm
    extra = 1
    readonly_fields = ('ora_fine',)
    ordering = ('tipo_ripetizione', 'giorno_settimana', 'ora_inizio')
    autocomplete_fields = ('squadra_abituale', 'mezzo_abituale')
    fieldsets = (
        ('🗓️ Frequenza e Orari', {
            'fields': (
                ('tipo_ripetizione', 'giorno_settimana', 'giorno_mese'),
                ('ora_inizio', 'durata', 'ora_fine', 'orario_flessibile'),
            )
        }),
        ('👥 Squadra e Mezzo Abituali', {
            'fields': (
                ('squadra_abituale', 'mezzo_abituale', 'qualifica_richiesta'),
            )
        }),
        ('📅 Validità Contratto', {
            'fields': (
                ('data_inizio_contratto', 'data_fine_contratto'),
            )
        }),
    )

class StraordinarioInline(admin.StackedInline):
    model = RichiestaStraordinaria
    extra = 0

@admin.register(ProgrammazioneRicorrente)
class ProgrammazioneRicorrenteAdmin(KandorBaseAdmin):
    form = ProgrammazioneRicorrenteForm
    list_display = (
        'cliente', 'tipo_ripetizione', 'get_giorno_display',
        'ora_inizio', 'get_durata_display', 'ora_fine',
        'squadra_abituale', 'mezzo_abituale',
        'data_inizio_contratto', 'data_fine_contratto'
    )
    list_filter = ('tipo_ripetizione', 'giorno_settimana', 'squadra_abituale', 'mezzo_abituale')
    search_fields = ('cliente__ragione_sociale', 'squadra_abituale__nome', 'mezzo_abituale__targa')
    autocomplete_fields = ('cliente', 'squadra_abituale', 'mezzo_abituale')
    readonly_fields = ('ora_fine',)
    ordering = ('cliente', 'tipo_ripetizione', 'giorno_settimana', 'ora_inizio')
    fieldsets = (
        ('🏢 Cliente', {
            'fields': ('cliente',)
        }),
        ('🗓️ Frequenza e Orari', {
            'fields': (
                ('tipo_ripetizione', 'giorno_settimana', 'giorno_mese'),
                ('ora_inizio', 'durata', 'ora_fine', 'orario_flessibile'),
            )
        }),
        ('👥 Risorse Abituali', {
            'fields': (
                ('squadra_abituale', 'mezzo_abituale', 'qualifica_richiesta'),
            )
        }),
        ('📅 Periodo Contratto', {
            'fields': (
                ('data_inizio_contratto', 'data_fine_contratto'),
            )
        }),
    )

    @admin.display(description="Durata (HH:MM)", ordering='durata')
    def get_durata_display(self, obj):
        from .utils_ore import format_ore_hhmm
        if obj.durata is None:
            return "-"
        return f"{format_ore_hhmm(obj.durata)} ({obj.durata:g}h)"

    def get_giorno_display(self, obj):
        if obj.tipo_ripetizione == 'GIORNALIERO':
            return 'Ogni Giorno'
        elif obj.tipo_ripetizione in ('SETTIMANALE', 'BISETTIMANALE'):
            return obj.get_giorno_settimana_display() or '-'
        return f"Giorno {obj.giorno_mese}" if obj.giorno_mese else '-'
    get_giorno_display.short_description = 'Giorno'

class DotazioneCantiereInline(admin.TabularInline):
    model = DotazioneCantiere
    extra = 0
    fields = ('tipo', 'descrizione', 'matricola_codice', 'quantita', 'valore_stimato', 'stato', 'data_consegna', 'note')


class StoricoContrattoClienteInline(admin.TabularInline):
    model = StoricoContrattoCliente
    extra = 0
    fields = ('valido_dal', 'valido_al', 'ore_mensili_contratto', 'importo_mensile_contratto', 'note_variazione', 'created_at')
    readonly_fields = ('created_at',)
    ordering = ('-valido_dal', '-id')


@admin.register(StoricoContrattoCliente)
class StoricoContrattoClienteAdmin(KandorBaseAdmin):
    list_display = ('cliente', 'valido_dal', 'valido_al', 'ore_mensili_contratto', 'importo_mensile_contratto', 'importo_orario', 'note_variazione')
    list_filter = ('valido_dal', 'valido_al')
    search_fields = ('cliente__ragione_sociale', 'cliente__partita_iva', 'note_variazione')
    autocomplete_fields = ('cliente',)


@admin.register(RichiestaStraordinaria)
class RichiestaStraordinariaAdmin(KandorBaseAdmin):
    list_display = ('cliente', 'data_inizio', 'data_fine', 'ora_inizio', 'ora_fine', 'descrizione', 'completata', 'stato_fatturazione', 'prezzo_concordato', 'numero_fattura_rif')
    list_editable = ('completata', 'stato_fatturazione', 'prezzo_concordato')
    list_filter = ('stato_fatturazione', 'completata', 'data_inizio')
    search_fields = ('cliente__ragione_sociale', 'descrizione', 'numero_fattura_rif')
    autocomplete_fields = ('cliente',)

class DatiFatturazioneFilter(admin.SimpleListFilter):
    title = 'Dati per Fatturazione'
    parameter_name = 'dati_fatturazione'

    def __init__(self, request, params, model, model_admin):
        if params and isinstance(params, dict) and self.parameter_name in params:
            val = params[self.parameter_name]
            if isinstance(val, str):
                params = dict(params)
                params[self.parameter_name] = [val]
        super().__init__(request, params, model, model_admin)

    def lookups(self, request, model_admin):
        return (
            ('incompleti', '⚠️ Dati mancanti (Critici)'),
            ('telegram', '🤖 Registrati da Bot Telegram'),
            ('completi', '✅ Dati completi per fatturazione'),
        )

    def queryset(self, request, queryset):
        if self.value() == 'incompleti':
            from django.db.models import Q
            return queryset.filter(
                ((Q(partita_iva__isnull=True) | Q(partita_iva='')) &
                 (Q(codice_fiscale__isnull=True) | Q(codice_fiscale=''))) |
                Q(indirizzo_sede='') | Q(indirizzo_sede__isnull=True) |
                Q(note_mansioni__icontains='telegram')
            )
        elif self.value() == 'telegram':
            return queryset.filter(note_mansioni__icontains='telegram')
        elif self.value() == 'completi':
            from django.db.models import Q
            return queryset.filter(
                (Q(partita_iva__isnull=False) & ~Q(partita_iva='')) |
                (Q(codice_fiscale__isnull=False) & ~Q(codice_fiscale=''))
            ).filter(
                indirizzo_sede__isnull=False
            ).exclude(indirizzo_sede='')
        return queryset


class SospensioneFestivitaClienteInline(admin.TabularInline):
    model = SospensioneFestivitaCliente
    extra = 0
    fields = ('data_inizio', 'data_fine', 'motivo', 'comunicata_il', 'attiva', 'note')
    verbose_name = "Sospensione Festività"
    verbose_name_plural = "⏸️ Sospensioni per Festività Comunicata dal Cliente"
    classes = ('collapse',)


@admin.register(Cliente)
class ClienteAdmin(KandorBaseAdmin):
    list_display = ('ragione_sociale', 'fatturazione_badge', 'turni_flessibili_badge', 'indirizzo_sede', 'ore_mensili_contratto', 'importo_mensile_contratto', 'dotazioni_badge', 'procedure_cliente_badge', 'pdf_turni_badge')
    list_filter = (DatiFatturazioneFilter,)
    search_fields = ('ragione_sociale', 'partita_iva', 'codice_fiscale')
    filter_horizontal = ('operatori_turni_flessibili', 'squadre_turni_flessibili')
    inlines = [ProgrammazioneInline, StraordinarioInline, SospensioneFestivitaClienteInline, DotazioneCantiereInline, StoricoContrattoClienteInline]
    actions = ['duplica_per_nuova_sede', 'avvia_disdetta_action', 'scarica_pdf_turni_settimana_action', 'scarica_pdf_turni_mese_action']

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        if db_field.name == 'operatori_turni_flessibili':
            kwargs['queryset'] = Dipendente.objects.exclude(stato='INATTIVO').order_by('cognome', 'nome')
        elif db_field.name == 'squadre_turni_flessibili':
            kwargs['queryset'] = Squadra.objects.all().order_by('nome')
        return super().formfield_for_manytomany(db_field, request, **kwargs)

    @admin.display(description="🔄 Turni Flessibili")
    def turni_flessibili_badge(self, obj):
        if not obj or not obj.pk:
            return "—"
        n_op = obj.operatori_turni_flessibili.count()
        n_sq = obj.squadre_turni_flessibili.count()
        if not n_op and not n_sq:
            return "—"
        parts = []
        if n_op:
            parts.append(f"{n_op} op.")
        if n_sq:
            parts.append(f"{n_sq} sq.")
        lbl = " · ".join(parts)
        return format_html(
            '<span style="background:#EFF6FF; color:#1D4ED8; border:1px solid #BFDBFE; padding:2px 7px; border-radius:6px; font-size:11px; font-weight:700; white-space:nowrap;">🔄 {}</span>',
            lbl,
        )

    @admin.display(description="🧾 Fatturazione")
    def fatturazione_badge(self, obj):
        if not obj or not obj.pk:
            return "—"
        has_piva_cf = bool((obj.partita_iva and obj.partita_iva.strip()) or (obj.codice_fiscale and obj.codice_fiscale.strip()))
        has_indirizzo = bool(obj.indirizzo_sede and len(obj.indirizzo_sede.strip()) >= 3)
        has_canone = bool((obj.importo_mensile_contratto and obj.importo_mensile_contratto > 0) or (obj.ore_mensili_contratto and obj.ore_mensili_contratto > 0))

        mancanti = []
        if not has_piva_cf:
            mancanti.append("P.IVA/CF")
        if not has_indirizzo:
            mancanti.append("Sede")
        if not has_canone:
            mancanti.append("Canone/Ore")

        if not mancanti:
            return mark_safe(
                '<span style="background:#ECFDF5; color:#065F46; border:1px solid #A7F3D0; padding:2px 7px; border-radius:6px; font-size:11px; font-weight:700;">✅ Pronta</span>'
            )

        lbl = ", ".join(mancanti)
        return format_html(
            '<span style="background:#FFF1F2; color:#E11D48; border:1px solid #FECDD3; padding:2px 7px; border-radius:6px; font-size:11px; font-weight:700;" title="Mancano: {}">⚠️ Mancano: {}</span>',
            lbl, lbl
        )

    @admin.display(description="📄 PDF Turni")
    def pdf_turni_badge(self, obj):
        if not obj or not obj.pk:
            return "—"
        from django.utils import timezone
        now = timezone.now()
        return format_html(
            '<div style="display:inline-flex; gap:4px; align-items:center;">'
            '<a href="/turni-clienti/pdf/?cliente_id={}&week=0" target="_blank" title="Verifica e scarica PDF turni settimana corrente" style="background:#0F172A; color:#F8FAFC; border:1px solid #334155; padding:2px 7px; border-radius:5px; font-size:10.5px; font-weight:700; text-decoration:none;">📄 Sett.</a>'
            '<a href="/turni-clienti/pdf/?cliente_id={}&mese={}&anno={}" target="_blank" title="Verifica e scarica PDF turni intero mese corrente" style="background:#0D9488; color:#FFFFFF; border:1px solid #0F766E; padding:2px 7px; border-radius:5px; font-size:10.5px; font-weight:700; text-decoration:none;">Mese</a>'
            '</div>',
            obj.pk, obj.pk, now.month, now.year
        )

    @admin.action(description="📄 Esporta PDF Turni dei clienti selezionati (Settimana Corrente)")
    def scarica_pdf_turni_settimana_action(self, request, queryset):
        pks = [str(c.pk) for c in queryset]
        if not pks:
            return
        from django.shortcuts import redirect
        return redirect(f"/turni-clienti/pdf/?cliente_id={','.join(pks)}&week=0")

    @admin.action(description="📄 Esporta PDF Turni dei clienti selezionati (Mese Corrente)")
    def scarica_pdf_turni_mese_action(self, request, queryset):
        pks = [str(c.pk) for c in queryset]
        if not pks:
            return
        from django.shortcuts import redirect
        now = timezone.now()
        return redirect(f"/turni-clienti/pdf/?cliente_id={','.join(pks)}&mese={now.month}&anno={now.year}")

    @admin.display(description="⚙️ Dotazioni Cantiere")
    def dotazioni_badge(self, obj):
        if not obj or not obj.pk:
            return "—"
        cnt = obj.dotazioni_cantiere.filter(stato__in=['IN_CANTIERE', 'DA_RITIRARE']).count()
        if cnt == 0:
            return format_html(
                '<a href="/magazzino-dotazioni/?cliente_id={}" style="color:#64748B; font-size:11px; text-decoration:none;">+ Dotazioni</a>',
                obj.pk,
            )
        return format_html(
            '<a href="/magazzino-dotazioni/?cliente_id={}" style="background:#ECFDF5; color:#065F46; border:1px solid #A7F3D0; padding:2px 7px; border-radius:6px; font-size:11px; font-weight:700; text-decoration:none;">⚙️ {} dotazioni</a>',
            obj.pk, cnt,
        )

    @admin.display(description="📋 Procedure / Disdetta")
    def procedure_cliente_badge(self, obj):
        if not obj or not obj.pk:
            return "—"
        pratiche = list(obj.procedure.all()[:3])
        if not pratiche:
            return format_html(
                '<a href="/procedure/?avvia_cliente={}" style="background:#EFF6FF; color:#1D4ED8; border:1px solid #BFDBFE; padding:3px 8px; border-radius:6px; font-size:11px; font-weight:700; text-decoration:none; white-space:nowrap;">+ Avvia Procedura</a>',
                obj.pk,
            )
        badges = []
        for p in pratiche:
            comp = p.passaggi_completati
            tot = p.totale_passaggi
            if p.stato == 'COMPLETATA':
                bg, fg, bd = '#DCFCE7', '#166534', '#86EFAC'
                icon = '✅'
            elif p.stato == 'ANNULLATA':
                bg, fg, bd = '#F1F5F9', '#64748B', '#CBD5E1'
                icon = '❌'
            else:
                bg, fg, bd = '#FEF3C7', '#B45309', '#FDE68A'
                icon = '⏳'
            nome_short = (p.modello.nome if p.modello else p.titolo)[:22]
            badges.append(
                f'<a href="/procedure/?pratica={p.pk}" style="background:{bg}; color:{fg}; border:1px solid {bd}; padding:2px 7px; border-radius:6px; font-size:11px; font-weight:700; text-decoration:none; white-space:nowrap;">'
                f'{icon} {nome_short} ({comp}/{tot})</a>'
            )
        badges.append(
            f'<a href="/procedure/?avvia_cliente={obj.pk}" style="background:#F8FAFC; color:#334155; border:1px solid #CBD5E1; padding:2px 6px; border-radius:6px; font-size:10.5px; font-weight:700; text-decoration:none;" title="Avvia nuova procedura per questo cliente">+</a>'
        )
        return mark_safe('<div style="display:inline-flex; gap:4px; flex-wrap:wrap; align-items:center;">' + ''.join(badges) + '</div>')

    @admin.action(description="📋 Avvia procedura 'Disdetta di un contratto' per i clienti selezionati")
    def avvia_disdetta_action(self, request, queryset):
        from django.utils import timezone
        ensure_default_procedure()
        modello = ModelloProcedura.objects.filter(nome__icontains='Disdetta').first() or ModelloProcedura.objects.filter(attivo=True).first()
        if not modello:
            self.message_user(request, "Nessun modello di procedura disponibile.", messages.ERROR)
            return
        created_count = 0
        for cliente in queryset:
            pratica = ProceduraAvviata.objects.create(
                modello=modello,
                cliente=cliente,
                data_avvio=timezone.now().date(),
                stato='IN_CORSO',
            )
            pratica.copia_passaggi_da_modello()
            created_count += 1
        self.message_user(
            request,
            f"✅ Avviata procedura '{modello.nome}' per {created_count} cliente/i. Puoi seguire e modificare i passaggi nella sezione Procedure.",
            messages.SUCCESS,
        )
    
    def duplica_per_nuova_sede(self, request, queryset):
        """Duplica i clienti selezionati per gestire sedi multiple."""
        count = 0
        for cliente in queryset:
            # Trova un nome univoco con suffisso sede
            base_name = cliente.ragione_sociale
            sede_num = 2
            new_name = f"{base_name} - Sede {sede_num}"
            while Cliente.objects.filter(ragione_sociale=new_name).exists():
                sede_num += 1
                new_name = f"{base_name} - Sede {sede_num}"
            
            # Crea il duplicato (senza pk per crearne uno nuovo)
            Cliente.objects.create(
                ragione_sociale=new_name,
                partita_iva='',  # P.IVA vuota per evitare duplicati unique
                codice_fiscale='',
                indirizzo_sede=f"INSERIRE INDIRIZZO SEDE {sede_num}",
                referente_nome=cliente.referente_nome,
                referente_ruolo=cliente.referente_ruolo,
                referente_data_nascita=cliente.referente_data_nascita,
                ore_mensili_contratto=0,
                importo_mensile_contratto=0,
                note_mansioni=f"Sede secondaria di: {base_name}",
            )
            count += 1
        
        self.message_user(
            request,
            f"✅ {count} cliente/i duplicato/i. Modifica indirizzo, ore e importo delle nuove sedi.",
            messages.SUCCESS
        )
    duplica_per_nuova_sede.short_description = "📋 Duplica per nuova sede"

@admin.register(Mezzo)
class MezzoAdmin(KandorBaseAdmin):
    list_display = (
        'targa', 'modello', 'stato', 'km_attuali',
        'scadenza_polizza_badge', 'scadenza_revisione_badge',
        'permesso_citta_alta_badge'
    )
    list_filter = ('stato',)
    search_fields = ('targa', 'modello', 'numero_permesso_citta_alta')

    @admin.display(description="Scadenza Polizza", ordering="scadenza_polizza")
    def scadenza_polizza_badge(self, obj):
        return self._render_scadenza_badge(obj.scadenza_polizza)

    @admin.display(description="Scadenza Revisione", ordering="scadenza_revisione")
    def scadenza_revisione_badge(self, obj):
        return self._render_scadenza_badge(obj.scadenza_revisione)

    @admin.display(description="Permesso Città Alta (BG)", ordering="scadenza_permesso_citta_alta")
    def permesso_citta_alta_badge(self, obj):
        suffix = f" (n. {obj.numero_permesso_citta_alta})" if obj.numero_permesso_citta_alta else ""
        return self._render_scadenza_badge(obj.scadenza_permesso_citta_alta, suffix=suffix)

    def _render_scadenza_badge(self, date_val, suffix=""):
        if not date_val:
            return mark_safe('<span style="color:#94A3B8;">—</span>')
        from django.utils import timezone
        from datetime import timedelta
        today = timezone.now().date()
        threshold = today + timedelta(days=30)
        formatted_date = date_val.strftime('%d/%m/%Y')
        if date_val < today:
            return format_html(
                '<span style="background:#FEE2E2;color:#991B1B;border:1px solid #FECACA;padding:3px 8px;border-radius:6px;font-weight:700;font-size:11px;">'
                '🔴 SCADUTO ({}{})</span>',
                formatted_date, suffix
            )
        elif date_val <= threshold:
            days = (date_val - today).days
            lbl = "Scade OGGI" if days == 0 else f"Scade tra {days} gg"
            return format_html(
                '<span style="background:#FEF3C7;color:#B45309;border:1px solid #FDE68A;padding:3px 8px;border-radius:6px;font-weight:700;font-size:11px;">'
                '🟠 {} ({}{})</span>',
                lbl, formatted_date, suffix
            )
        else:
            return format_html(
                '<span style="background:#DCFCE7;color:#166534;border:1px solid #BBF7D0;padding:3px 8px;border-radius:6px;font-weight:700;font-size:11px;">'
                '🟢 {} ({})</span>',
                formatted_date, suffix.strip(" ()") if suffix else "Regolare"
            )

@admin.register(Squadra)
class SquadraAdmin(KandorBaseAdmin):
    list_display = ('nome_con_componenti', 'caposquadra', 'get_responsabile_area')
    filter_horizontal = ('componenti',)
    search_fields = ('nome',)
    actions = ['send_team_message_action']

    class Media:
        css = {}
        # CSS iniettato inline via override changelist_view non necessario:
        # usiamo extrastyle nel template oppure un tag <style> nel campo HTML stesso.

    def nome_con_componenti(self, obj):
        from django.utils.html import format_html
        componenti = list(obj.componenti.all().order_by('cognome', 'nome'))
        if obj.caposquadra and obj.caposquadra not in componenti:
            componenti.insert(0, obj.caposquadra)
        if not componenti:
            return format_html('<strong>{}</strong>', obj.nome)
        # Costruiamo le righe senza backslash nelle espressioni f-string (Python 3.11)
        righe_parts = []
        for c in componenti:
            icona = '\u2b50 ' if c == obj.caposquadra else '\u2022 '
            nome_c = f'{c.cognome} {c.nome}'
            righe_parts.append(
                f'<div style="padding:3px 0;border-bottom:1px solid #eee;white-space:nowrap">'
                f'{icona}{nome_c}'
                f'</div>'
            )
        righe = ''.join(righe_parts)
        tid = f'sq-tt-{obj.pk}'
        # JS senza backslash nelle f-string: uso variabili per i valori con apici
        show_js = f"document.getElementById('{tid}').style.display='block'"
        hide_js = f"document.getElementById('{tid}').style.display='none'"
        nome = obj.nome
        html = (
            f'<span style="position:relative;display:inline-block"'
            f' onmouseenter="{show_js}"'
            f' onmouseleave="{hide_js}">'
            f'<strong style="cursor:help;border-bottom:1px dotted #999">{nome}</strong> '
            f'<span style="font-size:10px;color:#aaa">\U0001f465</span>'
            f'<div id="{tid}" style="display:none;position:absolute;top:110%;left:0;z-index:9999;'
            f'background:#fff;border:1px solid #ddd;border-radius:6px;padding:8px 12px;'
            f'min-width:200px;box-shadow:0 4px 12px rgba(0,0,0,.2);font-size:12px;line-height:1.6">'
            f'{righe}'
            f'</div>'
            f'</span>'
        )
        return mark_safe(html)
    nome_con_componenti.short_description = 'Nome'
    nome_con_componenti.allow_tags = True

    def get_responsabile_area(self, obj):
        ra = obj.responsabile_area.first()
        return f"{ra.dipendente} ({ra.nome_area})" if ra else "—"
    get_responsabile_area.short_description = "Responsabile Area"


    @admin.action(description='💬 Invia Messaggio alla Squadra')
    def send_team_message_action(self, request, queryset):
        if 'apply' in request.POST:
            from core.utils_kandor_chat import prepare_uploaded_attachments, send_and_record_telegram_to_employee
            message = (request.POST.get('message_text') or '').strip()
            uploaded_files = request.FILES.getlist('attachments')
            attachments = prepare_uploaded_attachments(uploaded_files)
            
            # Collect unique recipients
            recipients = set()
            for squad in queryset:
                for member in squad.componenti.all():
                    if member.telegram_chat_id:
                        recipients.add(member)
            
            count_success = 0
            for emp in recipients:
                if send_and_record_telegram_to_employee(emp, text=message, attachments=attachments):
                    count_success += 1
            
            self.message_user(request, f"Messaggio inviato a {count_success} membri unici delle squadre selezionate.")
            return None

        # Render intermediate page
        from django.shortcuts import render
        
        # Calculate stats for preview
        total_recipients = 0
        for squad in queryset:
            total_recipients += squad.componenti.count()

        return render(request, 'admin/core/squadra/send_message.html', {
            'squads': queryset,
            'total_recipients': total_recipients,
            'selected_ids': request.POST.getlist(admin.helpers.ACTION_CHECKBOX_NAME)
        })

    def delete_model(self, request, obj):
        from django.utils import timezone
        from .signals import gestisci_eliminazione_squadra
        today = timezone.now().date()
        gestisci_eliminazione_squadra(obj, cutoff_date=today)
        super().delete_model(request, obj)
        self.message_user(
            request,
            f"✅ Squadra '{obj.nome}' eliminata: rimossi solo i turni dal {today.strftime('%d/%m/%Y')} in poi. Tutti i turni e le ore del passato sono stati mantenuti.",
            messages.SUCCESS,
        )

    def delete_queryset(self, request, queryset):
        from django.utils import timezone
        from .signals import gestisci_eliminazione_squadra
        today = timezone.now().date()
        for obj in list(queryset):
            gestisci_eliminazione_squadra(obj, cutoff_date=today)
            obj.delete()
        self.message_user(
            request,
            f"✅ Squadre eliminate: rimossi solo i turni dal {today.strftime('%d/%m/%Y')} in poi. Tutti i turni e le ore del passato sono stati mantenuti.",
            messages.SUCCESS,
        )


class AssegnazioneInline(admin.TabularInline):
    model = AssegnazioneTurno
    extra = 1
    fields = ('cliente', 'orario_inizio_previsto', 'orario_fine_previsto', 'ore_previste_contratto', 'dipendenti_esclusi', 'mansione_svolta')
    filter_horizontal = ('dipendenti_esclusi',)
    verbose_name_plural = 'Assegnazioni turno (cliente, orari, ore contratto, dipendenti esclusi)'
    # Select2: ricerca per sottostringa nel campo cliente
    autocomplete_fields = ('cliente',)

@admin.register(Turno)
class TurnoAdmin(KandorBaseAdmin):
    list_display = ('data', 'squadra', 'mezzo')
    list_filter = ('data', 'squadra')
    search_fields = ('data', 'squadra__nome')  # Richiesto da autocomplete_fields
    inlines = [AssegnazioneInline]

admin.site.register(Qualifica)

@admin.register(AssegnazioneTurno)
class AssegnazioneTurnoAdmin(KandorBaseAdmin):
    search_fields = ('cliente__ragione_sociale', 'turno__squadra__nome')
    autocomplete_fields = ('cliente', 'turno')

@admin.register(TimeTracking)
class TimeTrackingAdmin(KandorBaseAdmin):
    list_display = ('dipendente', 'get_cliente', 'get_data', 'ore_dichiarate', 'get_note', 'source', 'is_validated')
    list_filter = ('is_validated', 'source', 'assegnazione__turno__data')
    search_fields = ('dipendente__cognome', 'dipendente__nome', 'assegnazione__cliente__ragione_sociale', 'note')
    list_editable = ('is_validated',)
    list_per_page = 50
    ordering = ('-assegnazione__turno__data',)
    actions = ['valida_ore']

    def get_note(self, obj):
        return obj.note or '—'
    get_note.short_description = 'Motivazione / Note'

    def get_cliente(self, obj):
        return obj.assegnazione.cliente.ragione_sociale
    get_cliente.short_description = 'Cliente'
    get_cliente.admin_order_field = 'assegnazione__cliente__ragione_sociale'

    def get_data(self, obj):
        return obj.assegnazione.turno.data
    get_data.short_description = 'Data'
    get_data.admin_order_field = 'assegnazione__turno__data'

    @admin.action(description="Valida ore selezionate (solo se inviate dal dipendente)")
    def valida_ore(self, request, queryset):
        from django.db.models import Q
        valid_qs = queryset.filter(Q(ore_dichiarate__gt=0) | Q(check_out__isnull=False))
        skipped = queryset.count() - valid_qs.count()
        updated = valid_qs.update(is_validated=True)
        if skipped > 0:
            self.message_user(
                request,
                f"{updated} ore validate. {skipped} record ignorati perché il dipendente non ha inviato ore.",
                messages.WARNING,
            )
        else:
            self.message_user(request, f"{updated} ore validate.", messages.SUCCESS)

from .models import MessaggioProgrammato
@admin.register(MessaggioProgrammato)
class MessaggioProgrammatoAdmin(KandorBaseAdmin):
    list_display = ('titolo', 'data_programmata', 'allegato', 'invia_a_tutti', 'inviato')
    list_filter = ('inviato', 'data_programmata')
    search_fields = ('titolo', 'testo')
    filter_horizontal = ('destinatari',)
    date_hierarchy = 'data_programmata'


@admin.register(ResponsabileArea)
class ResponsabileAreaAdmin(KandorBaseAdmin):
    list_display = ('dipendente', 'nome_area')
    search_fields = ('dipendente__cognome', 'dipendente__nome', 'nome_area')
    filter_horizontal = ('squadre',)


@admin.register(RichiestaSostituzione)
class RichiestaSostituzioneAdmin(KandorBaseAdmin):
    list_display = ('creata_il', 'get_data_turno', 'get_cliente', 'dipendente_assente', 'motivo_assenza', 'sostituto', 'stato', 'distanza_km', 'azione_seleziona_sostituti')
    list_filter = ('stato', 'motivo_assenza')
    search_fields = ('dipendente_assente__cognome', 'sostituto__cognome', 'assegnazione_originale__cliente__ragione_sociale')
    readonly_fields = ('creata_il', 'approvata_ra_il', 'inviata_sostituto_il', 'risposta_sostituto_il', 'sostituti_candidati', 'sostituto_corrente_idx')
    date_hierarchy = 'creata_il'
    actions = ['approva_selezionate', 'conferma_ufficio_selezionate']

    def get_data_turno(self, obj):
        return obj.assegnazione_originale.turno.data
    get_data_turno.short_description = 'Data Turno'
    get_data_turno.admin_order_field = 'assegnazione_originale__turno__data'

    def get_cliente(self, obj):
        return obj.assegnazione_originale.cliente.ragione_sociale
    get_cliente.short_description = 'Cliente'

    def azione_seleziona_sostituti(self, obj):
        count = len(obj.sostituti_candidati or [])
        if obj.stato in ('ACCETTATA', 'COMPLETATA') and obj.sostituto:
            return format_html(
                '<span style="color:#16A34A; font-weight:bold;">✅ {}</span> &nbsp;'
                '<button type="button" class="button" style="background:#475569; color:#fff; border:none; padding:4px 10px; border-radius:4px; font-size:11px; font-weight:bold; cursor:pointer;" onclick="apriModalSelezionaSostituti({})">🔄 Cambia Sostituto</button>',
                f"{obj.sostituto.cognome} {obj.sostituto.nome}", obj.id
            )
        elif obj.stato == 'INVIATA' and obj.sostituto:
            return format_html(
                '<button type="button" class="button" style="background:#2563EB; color:#fff; border:none; padding:5px 10px; border-radius:4px; font-size:11px; font-weight:bold; cursor:pointer; margin-right:4px;" onclick="confermaSostitutoUfficioDiretto({}, {}, \'{}\')">🏢 Conferma Ufficio ({})</button>'
                '<button type="button" class="button" style="background:#059669; color:#fff; border:none; padding:5px 10px; border-radius:4px; font-size:11px; font-weight:bold; cursor:pointer;" onclick="apriModalSelezionaSostituti({})">👥 Altri Candidati</button>',
                obj.id, obj.sostituto.id, f"{obj.sostituto.cognome} {obj.sostituto.nome}".replace("'", "\\'"), obj.sostituto.cognome, obj.id
            )
        lbl = f"👥 Scegli Sostituto ({count})" if count > 0 else "👥 Scegli / Conferma Sostituto"
        btn_color = "#059669" if obj.stato in ['APERTA', 'APPROVATA_RA', 'NESSUN_DISPONIBILE', 'RIFIUTATA'] else "#475569"
        return format_html(
            '<button type="button" class="button" style="background:{}; color:#fff; border:none; padding:5px 12px; border-radius:4px; font-weight:bold; cursor:pointer;" onclick="apriModalSelezionaSostituti({})">{}</button>',
            btn_color, obj.id, lbl
        )
    azione_seleziona_sostituti.short_description = 'Gestione Sostituto'

    def approva_selezionate(self, request, queryset):
        from .services import approva_e_invia_sostituto
        count = 0
        for richiesta in queryset.filter(stato='APERTA'):
            from django.utils import timezone
            richiesta.stato = 'APPROVATA_RA'
            richiesta.approvata_ra_il = timezone.now()
            richiesta.save()
            approva_e_invia_sostituto(richiesta.pk)
            count += 1
        self.message_user(request, f"{count} richieste approvate e inviate via Telegram.", messages.SUCCESS)
    approva_selezionate.short_description = "🚀 Approva e invia notifica Telegram ai sostituti"

    def conferma_ufficio_selezionate(self, request, queryset):
        from .services import assegna_sostituto_da_ufficio
        count = 0
        errori = 0
        for richiesta in queryset:
            if richiesta.sostituto_id:
                res = assegna_sostituto_da_ufficio(richiesta.pk, sostituto_id=richiesta.sostituto_id)
                if res.get('ok'):
                    count += 1
                else:
                    errori += 1
            else:
                errori += 1
        if count > 0:
            self.message_user(request, f"✅ {count} sostituzioni confermate direttamente dall'ufficio.", messages.SUCCESS)
        if errori > 0:
            self.message_user(request, f"⚠️ {errori} richieste non avevano ancora un sostituto selezionato (usa il pulsante '👥 Scegli / Conferma Sostituto').", messages.WARNING)
    conferma_ufficio_selezionate.short_description = "🏢 Conferma dall'Ufficio il sostituto indicato"


@admin.register(PropostaTurnoJolly)
class PropostaTurnoJollyAdmin(KandorBaseAdmin):
    list_display = ('id', 'data', 'cliente', 'destinatario_display', 'responsabile', 'ora_inizio', 'durata_ore', 'stato_badge', 'created_at')
    list_filter = ('stato', 'data')
    search_fields = ('cliente__ragione_sociale', 'operatore__cognome', 'operatore__nome', 'squadra__nome', 'responsabile__cognome', 'responsabile__nome')
    date_hierarchy = 'data'
    readonly_fields = ('created_at', 'updated_at', 'turno_creato', 'assegnazione_creata')

    def destinatario_display(self, obj):
        if obj.squadra:
            return f"👥 Squadra: {obj.squadra.nome}"
        if obj.operatore:
            return f"👤 {obj.operatore.cognome} {obj.operatore.nome}"
        return "N/D"
    destinatario_display.short_description = 'Destinatario'

    def stato_badge(self, obj):
        color_map = {
            'IN_ATTESA': '#EAB308',  # Giallo
            'ACCETTATO': '#16A34A',  # Verde
            'RIFIUTATO': '#DC2626',  # Rosso
            'ANNULLATO': '#64748B',  # Grigio
        }
        color = color_map.get(obj.stato, '#64748B')
        return format_html(
            '<span style="background:{}; color:#fff; padding:3px 8px; border-radius:4px; font-weight:bold; font-size:11px;">{}</span>',
            color, obj.get_stato_display()
        )
    stato_badge.short_description = 'Stato'


# ==============================================================================
# ADMIN PROCEDURE OPERATIVE & CHECKLIST
# ==============================================================================

class PassoModelloProceduraInline(admin.TabularInline):
    model = PassoModelloProcedura
    extra = 1
    fields = ('ordine', 'titolo', 'descrizione', 'obbligatorio')
    ordering = ('ordine', 'id')
    verbose_name = "Punto / Passaggio della Procedura"
    verbose_name_plural = "📋 Passaggi della Procedura (puoi modificare, aggiungere altri punti o spuntare 'Elimina' per toglierli)"


@admin.register(ModelloProcedura)
class ModelloProceduraAdmin(KandorBaseAdmin):
    list_display = ('nome', 'categoria', 'riepilogo_passaggi_badge', 'ordine', 'attivo', 'link_hub_procedure')
    list_editable = ('ordine', 'attivo')
    list_filter = ('categoria', 'attivo')
    search_fields = ('nome', 'descrizione', 'passaggi__titolo')
    inlines = [PassoModelloProceduraInline]
    ordering = ('ordine', 'nome')

    def changelist_view(self, request, extra_context=None):
        ensure_default_procedure()
        return super().changelist_view(request, extra_context=extra_context)

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        if form.instance and form.instance.pk:
            form.instance.riordina_passaggi()

    @admin.display(description="Passaggi Configurati")
    def riepilogo_passaggi_badge(self, obj):
        passi = list(obj.passaggi.order_by('ordine', 'id'))
        if not passi:
            return mark_safe('<span style="color:#94A3B8;">Nessun punto</span>')
        items_html = "".join(
            f'<span style="background:#F1F5F9; color:#334155; border:1px solid #CBD5E1; padding:2px 7px; border-radius:5px; font-size:11px; font-weight:600; white-space:nowrap;">'
            f'{p.ordine}) {p.titolo}</span>'
            for p in passi
        )
        return mark_safe(
            f'<div style="display:flex; flex-wrap:wrap; gap:5px; align-items:center;">'
            f'<strong style="color:#0F172A; font-size:11.5px; margin-right:4px;">{len(passi)} punti:</strong>{items_html}</div>'
        )

    @admin.display(description="Gestione Rapida")
    def link_hub_procedure(self, obj):
        return format_html(
            '<a href="/procedure/?tab=modelli&modello={}" style="background:#0F172A; color:#FFF; padding:4px 10px; border-radius:6px; font-size:11px; font-weight:700; text-decoration:none; white-space:nowrap;">⚙️ Gestisci / Avvia &rarr;</a>',
            obj.pk,
        )


class PassoProceduraAvviataInline(admin.TabularInline):
    model = PassoProceduraAvviata
    extra = 1
    fields = ('ordine', 'completato', 'titolo', 'descrizione', 'note_esecuzione', 'data_completamento')
    readonly_fields = ('data_completamento',)
    ordering = ('ordine', 'id')
    verbose_name = "Punto / Passaggio"
    verbose_name_plural = "✅ Checklist Passaggi (spunta i punti completati, aggiungine di nuovi o spunta 'Elimina' per toglierli)"


@admin.register(ProceduraAvviata)
class ProceduraAvviataAdmin(KandorBaseAdmin):
    list_display = ('titolo', 'modello', 'cliente', 'dipendente', 'avanzamento_badge', 'stato', 'data_avvio', 'data_scadenza', 'apri_checklist_btn')
    list_filter = ('stato', 'modello', 'data_avvio')
    search_fields = ('titolo', 'cliente__ragione_sociale', 'dipendente__cognome', 'dipendente__nome', 'note')
    autocomplete_fields = ('cliente', 'dipendente')
    inlines = [PassoProceduraAvviataInline]
    readonly_fields = ('data_completamento', 'created_at', 'updated_at')
    fieldsets = (
        ('📋 Dati Procedura', {
            'fields': (
                ('modello', 'stato'),
                'titolo',
                ('cliente', 'dipendente'),
                ('data_avvio', 'data_scadenza', 'data_completamento'),
                'note',
            ),
            'description': "Selezionando un Modello Procedura (es. 'Disdetta di un contratto') e salvando, tutti i passaggi vengono creati automaticamente nella checklist sottostante. Puoi sempre aggiungere o togliere punti anche su questa singola pratica."
        }),
    )

    def changelist_view(self, request, extra_context=None):
        ensure_default_procedure()
        return super().changelist_view(request, extra_context=extra_context)

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        obj = form.instance
        if obj and obj.pk:
            if not obj.passaggi.exists() and obj.modello_id:
                obj.copia_passaggi_da_modello()
            obj.ricalcola_stato()

    @admin.display(description="Avanzamento")
    def avanzamento_badge(self, obj):
        tot = obj.totale_passaggi
        comp = obj.passaggi_completati
        perc = obj.percentuale_completamento
        bg = '#DCFCE7' if (tot > 0 and comp == tot) else '#EFF6FF'
        fg = '#166534' if (tot > 0 and comp == tot) else '#1D4ED8'
        bar_col = '#16A34A' if (tot > 0 and comp == tot) else '#2563EB'
        return format_html(
            '<div style="display:inline-flex; align-items:center; gap:8px; min-width:130px;">'
            '  <div style="flex:1; height:8px; background:#E2E8F0; border-radius:99px; overflow:hidden; min-width:60px;">'
            '    <div style="width:{}%; height:100%; background:{}; border-radius:99px;"></div>'
            '  </div>'
            '  <span style="background:{}; color:{}; padding:2px 7px; border-radius:6px; font-size:11px; font-weight:700; white-space:nowrap;">{}/{} ({}%)</span>'
            '</div>',
            perc, bar_col, bg, fg, comp, tot, perc
        )

    @admin.display(description="Checklist Interattiva")
    def apri_checklist_btn(self, obj):
        return format_html(
            '<a href="/procedure/?pratica={}" style="background:#2563EB; color:#FFF; padding:4px 10px; border-radius:6px; font-size:11px; font-weight:700; text-decoration:none; white-space:nowrap;">☑️ Apri Checklist &rarr;</a>',
            obj.pk,
        )


@admin.register(LottoBustePaga)
class LottoBustePagaAdmin(KandorBaseAdmin):
    list_display = ('titolo', 'periodo', 'totale_pagine', 'totale_cedolini', 'apri_lotto_btn', 'created_at')
    search_fields = ('titolo', 'periodo', 'note')

    @admin.display(description="Gestione & Invio")
    def apri_lotto_btn(self, obj):
        return format_html(
            '<a href="/buste-paga/?lotto_id={}" style="background:#059669; color:#FFF; padding:4px 10px; border-radius:6px; font-size:11px; font-weight:700; text-decoration:none; white-space:nowrap;">📄 Apri &amp; Invia Buste Paga &rarr;</a>',
            obj.pk,
        )


@admin.register(CedolinoDipendente)
class CedolinoDipendenteAdmin(KandorBaseAdmin):
    list_display = ('nominativo_pdf', 'codice_fiscale', 'dipendente', 'periodo', 'netto_mese', 'numero_pagine', 'inviato_telegram', 'inviato_whatsapp', 'scaricato_dipendente')
    list_filter = ('periodo', 'inviato_telegram', 'inviato_whatsapp', 'scaricato_dipendente', 'lotto')
    search_fields = ('nominativo_pdf', 'codice_fiscale', 'dipendente__cognome', 'dipendente__nome')
    autocomplete_fields = ('dipendente',)


@admin.register(ProdottoMagazzino)
class ProdottoMagazzinoAdmin(KandorBaseAdmin):
    list_display = ('nome', 'codice', 'categoria', 'unita_misura', 'costo_unitario', 'giacenza_attuale', 'scorta_minima', 'fornitore_abituale', 'attivo')
    list_editable = ('costo_unitario', 'giacenza_attuale', 'scorta_minima', 'attivo')
    list_filter = ('categoria', 'attivo')
    search_fields = ('nome', 'codice', 'fornitore_abituale')

    def changelist_view(self, request, extra_context=None):
        ensure_default_prodotti_magazzino()
        return super().changelist_view(request, extra_context=extra_context)


@admin.register(DotazioneCantiere)
class DotazioneCantiereAdmin(KandorBaseAdmin):
    list_display = ('descrizione', 'tipo', 'cliente', 'matricola_codice', 'quantita', 'valore_stimato', 'stato', 'data_consegna', 'note')
    list_editable = ('stato', 'quantita')
    list_filter = ('stato', 'tipo')
    search_fields = ('descrizione', 'matricola_codice', 'cliente__ragione_sociale', 'note')
    autocomplete_fields = ('cliente',)


@admin.register(ConsegnaRichiestaMateriale)
class ConsegnaRichiestaMaterialeAdmin(KandorBaseAdmin):
    list_display = ('data_richiesta', 'cliente', 'prodotto', 'descrizione_libera', 'quantita', 'costo_totale', 'urgenza', 'stato', 'richiesto_da', 'data_consegna')
    list_editable = ('stato', 'quantita')
    list_filter = ('stato', 'urgenza', 'data_richiesta')
    search_fields = ('cliente__ragione_sociale', 'descrizione_libera', 'prodotto__nome', 'note')
    autocomplete_fields = ('cliente', 'prodotto', 'richiesto_da', 'consegnato_da')


@admin.register(DotazionePersonaleDipendente)
class DotazionePersonaleDipendenteAdmin(KandorBaseAdmin):
    list_display = ('data_richiesta', 'dipendente', 'oggetto', 'taglia', 'quantita', 'stato', 'urgenza', 'data_consegna', 'consegnato_da', 'consegnato_da_user')
    list_editable = ('stato',)
    list_filter = ('stato', 'oggetto', 'taglia', 'urgenza', 'data_richiesta', 'data_consegna')
    search_fields = ('dipendente__cognome', 'dipendente__nome', 'taglia', 'note')
    autocomplete_fields = ('dipendente', 'consegnato_da')



@admin.register(IspezioneQualitaCantiere)
class IspezioneQualitaCantiereAdmin(KandorBaseAdmin):
    list_display = ('data_ispezione', 'cliente', 'ispettore', 'squadra_valutata', 'media_voto', 'esito', 'inviato_al_cliente', 'pdf_verbale_btn')
    list_filter = ('esito', 'inviato_al_cliente', 'data_ispezione')
    search_fields = ('cliente__ragione_sociale', 'ispettore__cognome', 'note_interne_squadra', 'messaggio_cortesia_cliente')
    autocomplete_fields = ('cliente', 'ispettore', 'squadra_valutata')

    @admin.display(description="Report PDF Cortesia")
    def pdf_verbale_btn(self, obj):
        return format_html(
            '<a href="/qualita-ispezioni/pdf/{}/" target="_blank" style="background:#0F172A; color:#FFF; padding:4px 10px; border-radius:6px; font-size:11px; font-weight:700; text-decoration:none; white-space:nowrap;">📄 Verbale PDF &rarr;</a>',
            obj.pk,
        )


class VoceAmbientePreventivoInline(admin.TabularInline):
    model = VoceAmbientePreventivo
    extra = 1
    fields = ('nome_ambiente', 'metri_quadri', 'resa_oraria_mq', 'passaggi_settimanali', 'giorni_preferiti', 'ora_inizio_suggerita', 'ore_per_intervento', 'ore_settimanali_ambiente')
    readonly_fields = ('ore_per_intervento', 'ore_settimanali_ambiente')


@admin.register(PreventivoCommerciale)
class PreventivoCommercialeAdmin(KandorBaseAdmin):
    list_display = ('numero_preventivo', 'ragione_sociale_prospect', 'totale_mq', 'ore_mensili_stimate', 'costo_vivo_mensile', 'canone_consigliato_mensile', 'canone_finale_offerto', 'stato', 'azioni_preventivo_btn')
    list_filter = ('stato', 'data_emissione')
    search_fields = ('numero_preventivo', 'ragione_sociale_prospect', 'indirizzo_cantiere', 'referente_nome')
    inlines = [VoceAmbientePreventivoInline]

    @admin.display(description="PDF & Conversione 1-Click")
    def azioni_preventivo_btn(self, obj):
        return format_html(
            '<a href="/preventivi-crm/?prev_id={}" style="background:#2563EB; color:#FFF; padding:4px 9px; border-radius:6px; font-size:11px; font-weight:700; text-decoration:none; margin-right:4px;">📐 Configura</a>'
            '<a href="/preventivi-crm/pdf/{}/" target="_blank" style="background:#0F172A; color:#FFF; padding:4px 9px; border-radius:6px; font-size:11px; font-weight:700; text-decoration:none;">📄 PDF</a>',
            obj.pk, obj.pk,
        )


@admin.register(TelegramConversationState)
class TelegramConversationStateAdmin(KandorBaseAdmin):
    list_display = ('chat_id', 'action', 'updated_at')
    list_filter = ('updated_at',)
    search_fields = ('chat_id',)
    readonly_fields = ('updated_at',)


@admin.register(SchedulerExecutionLog)
class SchedulerExecutionLogAdmin(KandorBaseAdmin):
    list_display = ('job_name', 'execution_date', 'status', 'worker_pid', 'executed_at')
    list_filter = ('job_name', 'execution_date')
    search_fields = ('job_name',)
    readonly_fields = ('executed_at',)


@admin.register(SospensioneFestivitaCliente)
class SospensioneFestivitaClienteAdmin(KandorBaseAdmin):
    list_display = ('cliente', 'data_inizio', 'data_fine', 'motivo', 'comunicata_il', 'attiva', 'created_at')
    list_filter = ('attiva', 'data_inizio', 'cliente')
    search_fields = ('cliente__ragione_sociale', 'motivo', 'note')
    list_editable = ('attiva',)
    date_hierarchy = 'data_inizio'


@admin.register(FestivitaPersonalizzata)
class FestivitaPersonalizzataAdmin(KandorBaseAdmin):
    list_display = ('nome', 'tipo', 'comune', 'get_data_o_ricorrenza', 'attiva')
    list_filter = ('tipo', 'attiva', 'comune')
    search_fields = ('nome', 'comune', 'note')
    list_editable = ('attiva',)

    @admin.display(description="Data o Ricorrenza")
    def get_data_o_ricorrenza(self, obj):
        if obj.data:
            return obj.data.strftime('%d/%m/%Y')
        if obj.giorno and obj.mese:
            return f"{obj.giorno:02d}/{obj.mese:02d} (ogni anno)"
        return "—"


# ==============================================================================
# ADMIN: MONITORAGGIO CREDITI IA & CONSUMI FATTURABILI AI CLIENTI
# ==============================================================================

try:
    from .models import IACreditWallet, IAConsumoLog

    @admin.register(IACreditWallet)
    class IACreditWalletAdmin(KandorBaseAdmin):
        list_display = (
            'id', 'saldo_residuo', 'ricariche_totali', 'costo_totale_consumato',
            'totale_chiamate', 'totale_token_input', 'totale_token_output',
            'ricarico_cliente_percentuale', 'ultimo_aggiornamento'
        )
        readonly_fields = ('ultimo_aggiornamento',)

    @admin.register(IAConsumoLog)
    class IAConsumoLogAdmin(KandorBaseAdmin):
        list_display = (
            'data_ora', 'operazione', 'cliente', 'token_totali',
            'costo_eur', 'prezzo_cliente_eur', 'fatturato'
        )
        list_filter = ('fatturato', 'operazione', 'cliente', 'data_ora')
        search_fields = ('operazione', 'cliente__ragione_sociale', 'note')
        list_editable = ('fatturato',)
        date_hierarchy = 'data_ora'
except Exception:
    pass


# ==============================================================================
# ADMIN: REGISTRO OPERAZIONI & CRONOLOGIA LAVORAZIONI (UNDO)
# ==============================================================================

try:
    from .models import RegistroOperazione

    @admin.register(RegistroOperazione)
    class RegistroOperazioneAdmin(KandorBaseAdmin):
        list_display = (
            'timestamp', 'modulo', 'tipo_azione', 'titolo', 'utente',
            'oggetto_descrizione', 'annullabile', 'annullata'
        )
        list_filter = ('modulo', 'tipo_azione', 'annullata', 'annullabile', 'timestamp', 'utente')
        search_fields = ('titolo', 'dettagli', 'oggetto_descrizione', 'oggetto_id', 'motivo_annullamento')
        readonly_fields = (
            'timestamp', 'data_annullamento', 'annullata_da'
        )
        date_hierarchy = 'timestamp'
except Exception:
    pass


@admin.register(RichiestaAvvalloOreExtra)
class RichiestaAvvalloOreExtraAdmin(KandorBaseAdmin):
    list_display = (
        'id', 'dipendente', 'data', 'cliente', 'ore_richieste', 'ore_approvate',
        'responsabile', 'stato', 'notifica_telegram_inviata', 'data_richiesta', 'data_risposta'
    )
    list_filter = ('stato', 'data', 'notifica_telegram_inviata', 'responsabile')
    search_fields = (
        'dipendente__cognome', 'dipendente__nome',
        'responsabile__cognome', 'responsabile__nome',
        'cliente__ragione_sociale', 'note', 'nota_responsabile', 'richiesto_da_nome',
    )
    autocomplete_fields = ('dipendente', 'cliente', 'responsabile', 'richiesto_da')
    readonly_fields = ('data_richiesta', 'data_risposta', 'timetracking')
    date_hierarchy = 'data'






