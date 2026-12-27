"""
Catalogo dichiarativo delle impostazioni dell'app.

Unica sorgente di verità per OGNI parametro configurabile: niente magic number
sparsi nella logica. I valori di default qui sono *dati editabili* (seed), non
costanti hardcoded nei call-site — il codice legge sempre via ``ConfigManager``.

Il catalogo espone anche i metadati (tipo, area, gruppo, label, descrizione,
vincoli) così il frontend può renderizzare la pagina impostazioni in modo
data-driven, senza mappe hardcoded lato UI.

Provider-agnostico: nessun nome di provider concreto compare qui.

--------------------------------------------------------------------------
Tassonomia dichiarativa (area / gruppo)
--------------------------------------------------------------------------
Oltre al ``group`` (già esistente: un raggruppamento "fine", spesso 1:1 con
un concetto tecnico o un provider), ogni impostazione dichiara ora anche
un ``area``: l'asse "grosso" pensato per l'utente, non per il motore.
Quattro aree, in questo ordine di visualizzazione:

    1. account   — le impostazioni che riguardano la persona che usa l'app.
    2. providers — quali provider esistono, come sono configurati, quale è attivo.
    3. library   — cosa finisce in libreria e come ci arriva.
    4. system    — deployment e concerns dell'operatore.

Ogni gruppo appartiene a ESATTAMENTE un'area (vedi ``GROUP_AREAS``): è
l'invariante che impedisce il problema che questa tassonomia risolve — un
gruppo "generale" che finisce per ospitare impostazioni concettualmente
diverse perché nessuno ha mai dovuto scegliere dove altro metterle.

Le impostazioni dichiarate da un provider (``BaseProvider.config_schema``)
appartengono SEMPRE all'area ``providers``, sotto il gruppo che è il nome del
provider stesso — automaticamente: nessun provider imposta mai il proprio
``area`` a mano (vedi ``settings_resolver.merged_schema``, che lo forza in
fase di merge). Label/descrizione di QUEL gruppo (il provider) non vivono qui
— vengono dalla ``ProviderInfo`` esposta da ``GET /providers``, mai da una
mappa hardcoded nel core.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Literal, Protocol

from . import download_policy, provider_login, user_auth
from musizeer_sdk.capabilities import CAPABILITY_UNLIKE_SAVED_TRACK
from musizeer_sdk.context import (
    DEFAULT_CONNECT_TIMEOUT,
    DEFAULT_DOWNLOAD_TIMEOUT,
    DEFAULT_HTTP_TIMEOUT,
    DEFAULT_STREAM_START_TIMEOUT,
)
from .routines import ROUTINES, enabled_setting_key, interval_setting_key

# ``folder``: a root folder plus a relative path inside it (ADR-0008, ``core/folders.py``); the stored value is
# ``{"root_id": "<id>", "path": "<relative>"}`` and there is no default root: a folder is whatever the administrator sets.
SettingType = Literal["bool", "int", "float", "string", "enum", "list", "provider_ref", "folder"]

# Governance di scrittura di un'impostazione:
#   system                       — deployment-wide, scrivibile solo da admin.
#   user                         — per-utente, ogni utente scrive il proprio valore.
#   system_with_user_override    — default globale che ogni utente può sovrascrivere
#                                   per sé (es. metadata_provider_priority).
SettingScope = Literal["system", "user", "system_with_user_override"]

# Tipo di requisito dichiarativo (vedi Requirement sotto).
RequirementKind = Literal["provider_category_usable", "setting_set"]

# Sentinel per SettingDef.fail_safe: distingue "nessun fail_safe dichiarato"
# da "il fail_safe dichiarato è None" (None può essere un default legittimo,
# es. sync_provider). Mai confrontato per valore, solo per identità.
_NO_FAIL_SAFE = object()


@dataclass(frozen=True)
class Requirement:
    """Un singolo requisito che una SettingDef può porre per essere
    DISPONIBILE — diverso da ``visible_when`` (quello risponde a "va mostrata
    in UI?", questo risponde a "ha senso che sia accesa?"). Due tipi, entrambi
    provider-agnostici (nessun nome di provider concreto compare mai qui):

    - "provider_category_usable": soddisfatto quando ESISTE almeno un
      provider REGISTRATO in ``provider_category`` che è "usable" — stessa
      identica definizione di "usable" già esposta da ``GET /providers``
      (vedi ``settings_resolver.compute_provider_usable``): configurazione
      valida (``validate_config``) e, dove il contratto della categoria offre
      un check di disponibilità aggiuntivo (es. ``IdentificationProvider.
      is_available()``), che quel check passi.
    - "setting_set": soddisfatto quando il valore EFFETTIVO dell'impostazione
      ``setting_key`` non è vuoto (vedi ``settings_resolver.is_empty_value``).
      Usato per esprimere "un certo provider è attivo" quando quella scelta è
      già, essa stessa, un'impostazione ``provider_ref`` (es. "un sync
      provider è attivo" == "l'impostazione 'sync_provider' è valorizzata").
    """

    kind: RequirementKind
    provider_category: str | None = None
    setting_key: str | None = None


def requires_provider_category(category: str) -> Requirement:
    """Requisito: esiste almeno un provider usable nella categoria data."""
    return Requirement(kind="provider_category_usable", provider_category=category)


def requires_setting(key: str) -> Requirement:
    """Requisito: l'impostazione ``key`` ha un valore effettivo non vuoto."""
    return Requirement(kind="setting_set", setting_key=key)


class SettingRefused(Exception):
    """A ``SettingDef.guard_on`` check refuses the value: ``error_code`` is the stable,
    translatable code the API answers with, ``message`` the readable text (never a secret)."""

    def __init__(self, error_code: str, message: str) -> None:
        self.error_code = error_code
        self.message = message
        super().__init__(message)


class GuardFacts(Protocol):
    """What a ``guard_on`` check may ask about the deployment, answered by the host
    (``services/settings.py``: ``SettingsService._guard_facts``): the catalogue is pure and reads
    no database, so the facts come in as an argument."""

    def has_usable_administrator(self) -> bool:
        """An ACTIVE administrator account a person can sign in to (``db.user_service``)."""
        ...


def _strong_auth_secret(facts: GuardFacts) -> None:  # noqa: ARG001
    """Sessions are signed with ``MUSIZEER_AUTH_SECRET``: authentication cannot be turned on while it is
    missing, short or a placeholder (``user_auth.require_strong_secret``, the rule startup asks too)."""
    try:
        user_auth.require_strong_secret()
    except user_auth.InsecureAuthSecret as insecure:
        raise SettingRefused("auth_secret_insecure", str(insecure)) from insecure


def _an_administrator_can_sign_in(facts: GuardFacts) -> None:
    """With authentication on every admin route needs an administrator's session: turning it on
    while none can sign in would lock the owner out of the app with no way back in but the
    database. Create one first (Administration › Users, or the guided step of the settings page)."""
    if not facts.has_usable_administrator():
        raise SettingRefused(
            "no_admin_account",
            "Authentication cannot be turned on: no active administrator account exists to sign in with. "
            "Create an administrator first.",
        )


def _authentication_may_turn_on(facts: GuardFacts) -> None:
    """Both conditions of turning authentication on: sessions can be signed, and someone can sign in."""
    _strong_auth_secret(facts)
    _an_administrator_can_sign_in(facts)


@dataclass(frozen=True)
class SettingDef:
    """Definizione di una singola impostazione configurabile."""

    key: str
    type: SettingType
    default: Any
    group: str
    label: str
    description: str = ""
    # Asse grosso, orientato all'utente (vedi il modulo docstring). Per una
    # voce del CATALOG è sempre valorizzato tramite GROUP_AREAS (mai a mano,
    # vedi la factory `_entry` più sotto); per una voce di provider viene
    # forzato in fase di merge (settings_resolver.merged_schema), mai
    # dichiarato dal provider stesso.
    area: str = ""
    # Governance di scrittura (vedi SettingScope). `admin_only` sotto è una
    # property derivata mantenuta per compatibilità con i call-site esistenti.
    scope: SettingScope = "system"
    # Vincoli opzionali (usati dalla UI e per la validazione).
    options: tuple[str, ...] | None = None       # per type == "enum"
    minimum: float | None = None
    maximum: float | None = None
    step: float | None = None
    # Se True il valore è un segreto: la UI non lo mostra in chiaro.
    secret: bool = False
    # Per type == "provider_ref": la categoria di provider referenziata
    # (es. "storage", "sync"). Stringa libera, mai una lista hardcoded.
    provider_category: str | None = None
    # Coppie (altra chiave, valore richiesto) che devono valere TUTTE perché
    # questa impostazione sia mostrata. Tupla di tuple (non dict) perché
    # SettingDef è frozen/hashable.
    visible_when: tuple[tuple[str, Any], ...] | None = None
    # Se False, l'impostazione è opzionale (il provider la dichiara con ``ProviderSetting.required``).
    required: bool = True
    # Requisiti di DISPONIBILITÀ (vedi Requirement sopra) — decidono se questa
    # impostazione ha senso di essere accesa nello stato attuale, non se va
    # mostrata (quello resta visible_when). Valutati da
    # settings_resolver/services.settings e esposti additivamente da
    # GET /settings/schema (available/unavailable_reason), enforcati sulla
    # scrittura (PATCH /settings): vedi services/settings.write_values.
    requires: tuple[Requirement, ...] = ()
    # True per un'impostazione che ha una pagina dedicata (es. i routine di
    # sistema, vedi GROUP_ROUTINES) e che quindi la pagina impostazioni
    # GENERICA deve saltare — resta comunque una SettingDef a pieno titolo
    # (schema/valori/scrittura passano dalla stessa pipeline dichiarativa),
    # solo non va renderizzata li'. Il frontend deve filtrare su questo
    # flag in GET /settings/schema (vedi to_public) invece di riconoscere le
    # chiavi per prefisso.
    hidden: bool = False
    # (valore, messaggio): scegliere questo valore dalla UI chiede prima una
    # conferma esplicita (es. spegnere l'autenticazione). Il messaggio è il
    # testo di ripiego; la UI traduce ``settings.confirm.<key>``.
    confirm_on: tuple[Any, str] | None = None
    # (valore, controllo): una scrittura che porta l'impostazione a ``valore``
    # passa prima dal controllo, che solleva ``SettingRefused`` se il
    # deployment non regge (es. accendere l'autenticazione con un segreto
    # debole). Portarla a un altro valore non lo chiama mai. Mai serializzato.
    guard_on: tuple[Any, Callable[[GuardFacts], None]] | None = None
    # Valore servito da ConfigManager mentre lo store non è MAI stato letto
    # con successo da questa istanza (DB irraggiungibile, o app avviata prima
    # della migrazione) — finestra distinta dal "degrado dopo un successo"
    # (quello mantiene la cache precedente, vedi ConfigManager). Non
    # dichiarato per la maggior parte delle chiavi: quelle usano il default
    # del catalogo anche in quella finestra, comportamento invariato. Va
    # dichiarato solo per un'impostazione il cui default è permissivo dal
    # punto di vista di sicurezza/privacy (vedi auth_enabled). Mai serializzato
    # al frontend (to_public() non lo include).
    fail_safe: Any = _NO_FAIL_SAFE
    # Chiave di capability (``musizeer_sdk.capabilities.CAPABILITY_*``) attraverso cui
    # questa impostazione agisce sui provider: la UI elenca accanto al
    # controllo i provider che la dichiarano (``capabilities`` in GET
    # /providers) e lo stato dell'account dell'utente su ciascuno. Mai un nome
    # di provider.
    provider_capability: str | None = None
    # Per type == "folder": the path inside the root folder the interface SUGGESTS (relative, normalized), never a
    # default: an unset folder is unset (ADR-0008). For a provider's folder it is the ``default`` the provider declared.
    suggested_path: str | None = None
    # Per type == "folder": the host itself writes into it (the working folder), so the root has to be mounted where
    # the application runs too, not only in the gateway (checked when the setting is written).
    host_side: bool = False

    @property
    def admin_only(self) -> bool:
        """Derivato da scope: True solo per le impostazioni system-wide."""
        return self.scope == "system"

    def to_public(self) -> dict[str, Any]:
        """Rappresentazione serializzabile per il frontend (senza valori segreti)."""
        return {
            "key": self.key,
            "type": self.type,
            "group": self.group,
            "area": self.area,
            "label": self.label,
            "description": self.description,
            # Chiavi con cui la UI traduce label e descrizione; il testo del
            # catalogo resta il ripiego quando il dizionario non le ha.
            "label_key": f"settings.labels.{self.key}",
            "description_key": f"settings.descriptions.{self.key}",
            "provider_capability": self.provider_capability,
            "suggested_path": self.suggested_path,
            "admin_only": self.admin_only,
            "scope": self.scope,
            "options": list(self.options) if self.options else None,
            "minimum": self.minimum,
            "maximum": self.maximum,
            "step": self.step,
            "secret": self.secret,
            "provider_category": self.provider_category,
            "required": self.required,
            "hidden": self.hidden,
            # Chiave di traduzione di ogni opzione di un enum, nello stesso
            # ordine di ``options`` (la UI mostra il valore grezzo solo se la
            # chiave manca).
            "option_label_keys": (
                [f"settings.options.{self.key}.{option}" for option in self.options] if self.options else None
            ),
            "confirm": (
                {
                    "value": self.confirm_on[0],
                    "message_key": f"settings.confirm.{self.key}",
                    "message": self.confirm_on[1],
                }
                if self.confirm_on else None
            ),
            "visible_when": (
                [list(pair) for pair in self.visible_when] if self.visible_when else None
            ),
        }


# ---------------------------------------------------------------------------
# Aree (ordine di visualizzazione lato UI).
# ---------------------------------------------------------------------------
AREA_ACCOUNT = "account"
AREA_PROVIDERS = "providers"
AREA_LIBRARY = "library"
AREA_SYSTEM = "system"

AREA_ORDER: tuple[str, ...] = (AREA_ACCOUNT, AREA_PROVIDERS, AREA_LIBRARY, AREA_SYSTEM)

AREA_LABELS: dict[str, str] = {
    AREA_ACCOUNT: "Account",
    AREA_PROVIDERS: "Providers",
    AREA_LIBRARY: "Library",
    AREA_SYSTEM: "System",
}


# ---------------------------------------------------------------------------
# Gruppi (raggruppamento fine, dentro un'area).
# ---------------------------------------------------------------------------
GROUP_ACCOUNT = "account"
GROUP_PROVIDER_SELECTION = "provider_selection"
GROUP_FILES = "files"
GROUP_SEARCH = "search"
GROUP_DOWNLOADS = "downloads"
# Which download requests wait for an admin (core/download_policy.py).
GROUP_DOWNLOAD_REQUESTS = "download_requests"
GROUP_INTEGRITY = "integrity"
GROUP_RECONCILIATION = "reconciliation"
# Identificazione e deduplicazione sono la stessa preoccupazione ("non tenere
# due copie della stessa traccia"): un gruppo solo, vedi la sua GroupMeta più
# sotto.
GROUP_IDENTIFICATION = "identification"
GROUP_LIBRARY_SYNC = "library_sync"
# The playlists users keep in Musizeer (services/playlists.py).
GROUP_PLAYLISTS = "playlists"
GROUP_AUTH = "auth"
# Configurazione (enabled/intervallo) dei "system routines" — generata da
# core/routines.py (RoutineDef), mai scritta a mano voce per voce (vedi
# _routine_settings più sotto). `hidden=True` su queste voci: la pagina
# impostazioni generica le salta, la futura pagina "System routines" le
# possiede.
GROUP_ROUTINES = "routines"

# Ogni gruppo del CATALOG appartiene a ESATTAMENTE un'area — unica sorgente
# di verità, usata sia per costruire ``area`` di ogni voce del CATALOG (vedi
# `_entry`) sia dai test come invariante strutturale. I gruppi di provider
# (nome del provider stesso) NON compaiono qui: la loro area è sempre
# AREA_PROVIDERS, forzata in ``settings_resolver.merged_schema``.
GROUP_AREAS: dict[str, str] = {
    GROUP_ACCOUNT: AREA_ACCOUNT,
    GROUP_PROVIDER_SELECTION: AREA_PROVIDERS,
    GROUP_FILES: AREA_LIBRARY,
    GROUP_DOWNLOADS: AREA_LIBRARY,
    GROUP_DOWNLOAD_REQUESTS: AREA_LIBRARY,
    GROUP_INTEGRITY: AREA_LIBRARY,
    GROUP_IDENTIFICATION: AREA_LIBRARY,
    GROUP_LIBRARY_SYNC: AREA_LIBRARY,
    GROUP_PLAYLISTS: AREA_LIBRARY,
    GROUP_AUTH: AREA_SYSTEM,
    GROUP_SEARCH: AREA_SYSTEM,
    GROUP_RECONCILIATION: AREA_SYSTEM,
    GROUP_ROUTINES: AREA_SYSTEM,
}


@dataclass(frozen=True)
class GroupMeta:
    """Metadati dichiarativi di un gruppo del CATALOG (non di provider)."""

    key: str
    label: str
    description: str
    area: str


# Ordine di visualizzazione: raggruppati per area (nell'ordine di AREA_ORDER),
# e dentro ciascuna area nell'ordine dichiarato qui. Questo tuple È l'ordine
# esplicito richiesto — nessun ordinamento implicito da un dict o da un set.
GROUPS: tuple[GroupMeta, ...] = (
    # ----- account -----
    GroupMeta(
        GROUP_ACCOUNT, "Account",
        "Personal preferences of the signed-in account: language, theme, library behaviour.",
        AREA_ACCOUNT,
    ),
    # ----- providers -----
    GroupMeta(
        GROUP_PROVIDER_SELECTION, "Provider selection",
        "Which provider is active for each role (storage, sync, download order).",
        AREA_PROVIDERS,
    ),
    # ----- library -----
    GroupMeta(
        GROUP_FILES, "Files",
        "Where and how downloaded files are saved: folder, covers, file name format.",
        AREA_LIBRARY,
    ),
    GroupMeta(
        GROUP_DOWNLOADS, "Download",
        "Concurrency, timeouts and retries of the download worker.",
        AREA_LIBRARY,
    ),
    GroupMeta(
        GROUP_DOWNLOAD_REQUESTS, "Download requests",
        "What happens when a user asks for a download, for each kind of request: it starts at once (Automatic), "
        "it always waits for an administrator (Needs approval), or it starts at once up to a number of tracks "
        "and waits beyond it (Automatic up to a limit). On top of that, a user may have only so many tracks "
        "approved in a period. Administrators are never held to these rules; a single user can have rules of "
        "their own, from Administration › Users.",
        AREA_LIBRARY,
    ),
    GroupMeta(
        GROUP_INTEGRITY, "Integrity",
        "Checks that every downloaded file is valid and complete.",
        AREA_LIBRARY,
    ),
    GroupMeta(
        GROUP_IDENTIFICATION, "Audio identification and deduplication",
        "Audio recognition by fingerprint, and removal of duplicate copies in the library. Today the two are "
        "independent: deduplication settles the conflicts reported by an external download system by comparing "
        "the declared quality of the files, without recognising the audio. Enabling identification here does "
        "not change, today, how duplicates are resolved.",
        AREA_LIBRARY,
    ),
    GroupMeta(
        GROUP_LIBRARY_SYNC, "Library sync",
        "How often saved tracks are imported from the metadata providers, and how the library is checked "
        "against the sync provider: two independent paths sharing this group.",
        AREA_LIBRARY,
    ),
    GroupMeta(
        GROUP_PLAYLISTS, "Playlist",
        "The playlists users keep in Musizeer: their own, or followed from a metadata provider.",
        AREA_LIBRARY,
    ),
    # ----- system -----
    GroupMeta(
        GROUP_AUTH, "Authentication",
        "Sign-in, registration and anonymous access to this instance.",
        AREA_SYSTEM,
    ),
    GroupMeta(
        GROUP_SEARCH, "Search",
        "Limits and time budget of searches across the metadata providers.",
        AREA_SYSTEM,
    ),
    GroupMeta(
        GROUP_RECONCILIATION, "Delegated downloads",
        "How the outcome of a download handed to an external system is learnt (webhook, poll, like reconciliation).",
        AREA_SYSTEM,
    ),
    GroupMeta(
        GROUP_ROUTINES, "System routines",
        "How often the periodic jobs run and whether they are enabled. "
        "Managed from their own page, not from this list.",
        AREA_SYSTEM,
    ),
)

_GROUPS_BY_KEY: dict[str, GroupMeta] = {g.key: g for g in GROUPS}

def _entry(
    key: str,
    type_: SettingType,
    default: Any,
    group: str,
    label: str,
    description: str = "",
    **kwargs: Any,
) -> SettingDef:
    """Factory per le voci del CATALOG (mai per le voci di provider): deriva
    ``area`` automaticamente da ``group`` tramite ``GROUP_AREAS``, così
    un'impostazione non può mai finire filata in un gruppo senza che l'area
    corretta segua a ruota — l'errore (un'area scelta a mano, incoerente col
    gruppo) non può proprio accadere, non solo "viene beccato da un test"."""
    return SettingDef(key, type_, default, group, label, description, area=GROUP_AREAS[group], **kwargs)


def _routine_settings() -> tuple[SettingDef, ...]:
    """Genera due SettingDef per OGNI routine dichiarato in
    ``core/routines.py`` (``routine.<key>.enabled``, bool;
    ``routine.<key>.interval_minutes``, int con ``minimum`` = il minimo
    dichiarato dal routine) — aggiungere un routine è un'unica riga in
    ``core/routines.py``, mai una SettingDef scritta a mano qui.

    ``hidden=True``: proprietà della futura pagina "System routines", non
    della pagina impostazioni generica (vedi SettingDef.hidden). Label e
    descrizione sono solo un fallback inglese breve — il frontend localizza
    per chiave del routine, mai da questo testo.
    """
    entries: list[SettingDef] = []
    for routine in ROUTINES:
        entries.append(_entry(
            enabled_setting_key(routine.key), "bool", routine.default_enabled, GROUP_ROUTINES,
            f"Routine '{routine.key}' enabled",
            f"Whether the '{routine.key}' system routine runs on its schedule.",
            hidden=True,
        ))
        entries.append(_entry(
            interval_setting_key(routine.key), "int", routine.default_interval_minutes, GROUP_ROUTINES,
            f"Routine '{routine.key}' interval (minutes)",
            f"How often, in minutes, the '{routine.key}' system routine runs.",
            minimum=routine.min_interval_minutes, hidden=True,
        ))
    return tuple(entries)


# Per kind: the mode label, the threshold label and the mode description.
_KIND_TEXTS = {
    download_policy.KIND_TRACK: (
        "Track requests", "Largest track request that starts at once (tracks)",
        "What happens when a user asks for a single track.",
    ),
    download_policy.KIND_ALBUM: (
        "Album requests", "Largest album request that starts at once (tracks)",
        "What happens when a user asks for an album.",
    ),
    download_policy.KIND_PLAYLIST: (
        "Playlist requests", "Largest playlist request that starts at once (tracks)",
        "What happens when a user asks for a playlist.",
    ),
    download_policy.KIND_ARTIST: (
        "Whole-artist requests", "Largest whole-artist request that starts at once (tracks)",
        "What happens when a user asks for everything by an artist.",
    ),
    download_policy.KIND_LIKED_ELSEWHERE: (
        "Likes download requests", "Largest likes download that starts at once (tracks)",
        "What happens when a user downloads the tracks they liked on other services that are not in the library.",
    ),
}

_THRESHOLD_DESCRIPTION = (
    "Only for Automatic up to a limit: the most tracks to download that start at once. "
    "Tracks already in the library or on their way do not count."
)


def _download_request_settings() -> tuple[SettingDef, ...]:
    """Le impostazioni della policy di approvazione dei download
    (``core/download_policy.py``): una modalità e una soglia per ogni tipo di
    richiesta, più la quota per utente. Generate da ``download_policy.KINDS``:
    un nuovo tipo di richiesta è una riga lì, mai una SettingDef scritta a
    mano. Solo admin (``scope="system"``): l'override per un singolo utente
    non passa dalle impostazioni, vedi ``services/download_requests.py``."""
    entries: list[SettingDef] = []
    for kind in download_policy.KINDS:
        mode_label, threshold_label, mode_description = _KIND_TEXTS[kind]
        rule = download_policy.DEFAULT_RULES[kind]
        entries.append(_entry(
            download_policy.mode_key(kind), "enum", rule.mode, GROUP_DOWNLOAD_REQUESTS,
            mode_label, mode_description,
            options=download_policy.MODES,
        ))
        entries.append(_entry(
            download_policy.threshold_key(kind), "int", rule.threshold, GROUP_DOWNLOAD_REQUESTS,
            threshold_label, _THRESHOLD_DESCRIPTION,
            minimum=1, maximum=100000, step=1,
            visible_when=((download_policy.mode_key(kind), download_policy.MODE_AUTO_UP_TO),),
        ))
    entries.append(_entry(
        download_policy.QUOTA_TRACKS_KEY, "int", download_policy.DEFAULT_QUOTA_TRACKS, GROUP_DOWNLOAD_REQUESTS,
        "Quota per user (tracks)",
        "How many tracks the approved requests of one user may queue in the period. A request that would go "
        "over it waits for an administrator, whatever its rule. 0 means no quota.",
        minimum=0, maximum=1000000, step=10,
    ))
    entries.append(_entry(
        download_policy.QUOTA_DAYS_KEY, "int", download_policy.DEFAULT_QUOTA_DAYS, GROUP_DOWNLOAD_REQUESTS,
        "Quota period (days)",
        "How many days back the quota counts: a sliding period, not a reset on a fixed date.",
        minimum=1, maximum=365, step=1,
    ))
    return tuple(entries)


# ---------------------------------------------------------------------------
# Il catalogo. I default preesistenti restano identici a prima (nessun cambio
# di comportamento, nessun cambio di valore, tipo, scope o vincolo): quello
# che cambia in questo passaggio è SOLO la tassonomia (group/area) sotto cui
# ogni voce è filata.
# ---------------------------------------------------------------------------

CATALOG: tuple[SettingDef, ...] = (
    # ======================= area: account =======================
    # Per-utente. Nessun default system-wide
    # per language/theme: la LORO assenza per un utente è un segnale, non un
    # dato mancante da colmare — significa "non ho ancora scelto", e il
    # frontend decide dal browser (lingua/tema di sistema). Un default
    # dichiarato qui serve solo come valore di fallback ragionevole per chi
    # non ha mai scelto nulla, mai come riga system.
    _entry("language", "enum", "en", GROUP_ACCOUNT,
           "Language", "Interface language. If not set, the browser's language is used.",
           scope="user", options=("en", "it")),
    _entry("theme", "enum", "system", GROUP_ACCOUNT,
           "Theme", "Look of the interface: light, dark or the operating system's.",
           scope="user", options=("light", "dark", "system")),
    # Sfondo animato dell'interfaccia: solo una preferenza di aspetto, scelta
    # da ciascuno (scope 'user', come tema e lingua). Spento di default: è
    # decorazione che costa CPU/GPU, quindi si accende per scelta. Il frontend
    # lo disegna solo su desktop (puntatore preciso, viewport larga) e mai con
    # prefers-reduced-motion in movimento; in modalità aperta (nessun account
    # a cui attribuirlo) resta spento. Le opzioni sono nomi di effetti grafici
    # dell'interfaccia, non di provider.
    _entry("background", "enum", "off", GROUP_ACCOUNT,
           "Animated background",
           "An animated background behind the interface, on desktop only (a wide screen with a mouse or trackpad). "
           "It never runs on phones or tablets, pauses while the tab is hidden and stays still if your system asks "
           "for reduced motion. Off until you choose one.",
           scope="user", options=("off", "aurora", "waves", "spectrum", "typography")),
    # Scope system_with_user_override: è sia una preferenza personale sia un
    # default globale — un admin che lo edita sta configurando il default per
    # chi non ha ancora scelto. Vive in `account` perché è lì che una persona
    # la incontra; dove e come un admin edita il default è una scelta della
    # UI, non di questa tassonomia.
    _entry("metadata_provider_priority", "list", [], GROUP_ACCOUNT,
           "Metadata provider priority", "Priority order of the metadata providers.",
           scope="system_with_user_override", provider_category="metadata"),
    # La rimozione di un preferito si ricorda sempre (RemovedFavorite): questa
    # voce decide solo se il like viene tolto ANCHE dal provider d'origine
    # (dove l'API lo permette: CAPABILITY_UNLIKE_SAVED_TRACK). Scope 'user',
    # non 'system_with_user_override': agisce sull'account personale di chi
    # toglie il preferito, quindi è una scelta che solo quella persona può
    # fare — un default deciso da un admin agirebbe sugli account di altri
    # senza che l'abbiano scelto. In modalità aperta non c'è un utente a cui
    # attribuirla: resta spenta.
    _entry("unlike_on_origin_providers", "bool", False, GROUP_ACCOUNT,
           "Also remove the like where it came from",
           "When you remove a favorite, the like is also removed from the providers it was imported from, where "
           "their API allows it. It only acts on the accounts you connected yourself, never on shared ones. "
           "Off until you turn it on.",
           scope="user", provider_capability=CAPABILITY_UNLIKE_SAVED_TRACK),

    # ======================= area: providers =======================
    # Nessun default: il catalogo non nomina provider (Golden Rule). Finché non
    # se ne sceglie uno non c'è storage (download, stream e scansione lo
    # gestiscono come "nessuno storage"); la migrazione 0040 ha scritto il
    # valore alle installazioni che si affidavano al vecchio default.
    _entry("storage_provider", "provider_ref", None, GROUP_PROVIDER_SELECTION,
           "Storage provider", "The active storage provider.", provider_category="storage",
           required=False),
    _entry("sync_provider", "provider_ref", None, GROUP_PROVIDER_SELECTION,
           "Sync provider", "The active sync provider (optional).", provider_category="sync",
           required=False),
    # `provider_category` qui non serve a validate_value/coerce_value (un
    # "list" non è convalidato contro l'elenco provider come un
    # "provider_ref" — è un ordine, non una singola selezione) ma è la stessa
    # informazione dichiarativa di cui la UI ha bisogno per sapere QUALE
    # categoria di GET /providers questo ordine riguarda, così il frontend
    # non tiene una propria mappa chiave->categoria. Dichiarare la categoria
    # fa anche di questa lista un ORDINE di provider (`provider_order_settings`):
    # il valore salvato è una preferenza, chi legge usa l'ordine effettivo di
    # `services/provider_order.py`.
    _entry("download_provider_order", "list", [], GROUP_PROVIDER_SELECTION,
           "Download provider order", "The order in which the download providers are tried.",
           provider_category="download"),

    # ======================= area: library =======================
    # ----- File -----
    # The working folder (ADR-0008): where the host creates the temporary folders the providers write and read files in
    # (``<working folder>/<provider>/<random>``) and keeps the files waiting for the storage (``held-uploads``). A root
    # folder plus a path, with NO default: until the administrator sets it downloads are blocked
    # (``working_folder_not_set``). The host pushes it to the gateway; there is no copy in the environment.
    _entry("workspace_dir", "folder", None, GROUP_FILES,
           "Working folder",
           "Where Musizeer downloads and works: the temporary folders the providers write and read files in, and the files waiting to be stored. A root folder plus a path inside it, with no default: until it is set, downloads are blocked. Keep it out of the folder your music server reads.",
           required=False, suggested_path=".musizeer-work", host_side=True),
    _entry("held_upload_max_age_hours", "int", 72, GROUP_FILES,
           "Retention of files waiting for upload (h)",
           "A downloaded file whose save to the storage failed stays in the working folder and only the upload is retried; after this many hours it is deleted (the download will start over).",
           minimum=1, maximum=720, step=1),
    _entry("save_cover", "bool", True, GROUP_FILES,
           "Save covers", "Download and save the cover art along with the track."),
    _entry("track_format", "string",
           "{artist}/{album}/{track_number:02d}. {title}", GROUP_FILES,
           "Track file format",
           "A str.format() template: {artist} {album} {title} {track_number} {release_year}."),
    _entry("stream_start_timeout", "int", DEFAULT_STREAM_START_TIMEOUT, GROUP_FILES,
           "Playback start timeout (s)",
           "How long the storage is waited for at each step before the first byte of a playback (connection, sign-in, opening the transfer). Short: the listener is waiting, and if the storage does not answer the sync provider's copy is played.",
           minimum=1, maximum=60, step=1),
    _entry("storage_stream_cooldown_seconds", "int", 120, GROUP_FILES,
           "Storage rest after a failed playback (s)",
           "After the storage was unreachable during a playback, for this long the sync provider's copy (if any) is played directly without trying the storage again. 0 means never.",
           minimum=0, maximum=3600, step=10),

    # ----- Download / worker -----
    _entry("max_concurrent_downloads", "int", 2, GROUP_DOWNLOADS,
           "Concurrent downloads", "The most downloads that run in parallel (worker_concurrency).",
           minimum=1, maximum=16, step=1),
    _entry("max_retries", "int", 5, GROUP_DOWNLOADS,
           "Maximum retries", "The most attempts after a *transient* failure (not-found fails at once).",
           minimum=0, maximum=10, step=1),
    _entry("retry_delay_seconds", "int", 60, GROUP_DOWNLOADS,
           "Retry delay (s)",
           "Base of the exponential backoff between attempts: it doubles at each attempt, with some randomness.",
           minimum=0, maximum=3600, step=1),
    _entry("retry_max_delay_seconds", "int", 3600, GROUP_DOWNLOADS,
           "Maximum retry delay (s)", "Ceiling of the wait between two attempts.",
           minimum=0, maximum=86400, step=60),
    _entry("provider_cooldown_errors", "int", 5, GROUP_DOWNLOADS,
           "Provider rest after N errors",
           "After this many consecutive transient errors a download provider is skipped for a while: downloads that find it resting wait for the rest to end instead of using up their attempts. 0 means never.",
           minimum=0, maximum=100, step=1),
    _entry("provider_cooldown_seconds", "int", 900, GROUP_DOWNLOADS,
           "Provider rest duration (s)", "How long a download provider rests after too many consecutive errors.",
           minimum=60, maximum=86400, step=60),
    _entry("transient_retry_after_hours", "int", 6, GROUP_DOWNLOADS,
           "Retry transient failures after (h)",
           "The transient-failures routine retries a track that failed on a temporary error after this many hours.",
           minimum=1, maximum=24 * 30, step=1),
    _entry("transient_retry_max_rounds", "int", 3, GROUP_DOWNLOADS,
           "Maximum rounds for transient failures",
           "How many times the routine retries the same track before leaving it failed.",
           minimum=1, maximum=20, step=1),
    _entry("transient_retry_batch_size", "int", 25, GROUP_DOWNLOADS,
           "Tracks per round",
           "How many tracks the routine queues again each time, so a whole mass failure is not poured onto the providers at once.",
           minimum=1, maximum=500, step=1),
    _entry("http_timeout", "int", DEFAULT_HTTP_TIMEOUT, GROUP_DOWNLOADS,
           "HTTP timeout (s)", "Timeout of the metadata API requests.",
           minimum=1, maximum=120, step=1),
    _entry("download_timeout", "int", DEFAULT_DOWNLOAD_TIMEOUT, GROUP_DOWNLOADS,
           "Download timeout (s)", "Timeout of the download of a single file.",
           minimum=5, maximum=1800, step=5),
    _entry("connect_timeout", "int", DEFAULT_CONNECT_TIMEOUT, GROUP_DOWNLOADS,
           "Connection timeout (s)",
           "Timeout for opening a connection to a file service (e.g. the FTP storage). Short: an unreachable service does not hold the worker.",
           minimum=1, maximum=120, step=1),
    _entry("download_soft_time_limit_seconds", "int", 240, GROUP_DOWNLOADS,
           "Download soft time limit (s)",
           "After this time the task tries to stop itself with a catchable exception.",
           minimum=30, maximum=3600, step=10),
    _entry("download_hard_time_limit_seconds", "int", 300, GROUP_DOWNLOADS,
           "Download hard time limit (s)",
           "Safety net: after this time the worker's child process is killed.",
           minimum=60, maximum=3600, step=10),
    _entry("provider_slot_wait_seconds", "int", 120, GROUP_DOWNLOADS,
           "Provider slot wait (s)",
           "How long a download waits for a provider with a concurrency limit to free up, before moving on to the next provider.",
           minimum=0, maximum=1800, step=10),

    # ----- Integrity -----
    _entry("verify_integrity_enabled", "bool", True, GROUP_INTEGRITY,
           "Integrity check", "Checks that every downloaded file can be decoded (ffmpeg) before accepting it."),
    _entry("verify_duration_tolerance_seconds", "int", 5, GROUP_INTEGRITY,
           "Duration tolerance (s)",
           "The largest gap between the expected duration (metadata) and the file's real duration before it is considered truncated.",
           minimum=0, maximum=60, step=1),
    _entry("verify_after_upload", "enum", "size", GROUP_INTEGRITY,
           "Post-upload check",
           "Re-check of the file after it is saved to the storage: off | size | full (stream back + ffmpeg).",
           options=("off", "size", "full")),

    # ----- Identification & dedup (un solo gruppo, vedi la sua GroupMeta
    # sopra) -----
    # La config SPECIFICA del provider (es. la chiave del suo servizio) vive
    # nel provider stesso (config_schema), NON qui. Qui solo i parametri generici.
    # requires=(requires_provider_category("identification"),): confermato
    # leggendo app/workers/tasks.py — ``_check_mislabel`` cerca un provider
    # ``registry.all_identification()`` il cui ``is_available()`` sia True e,
    # se non lo trova, e' un no-op (``return True, None``); la soglia di
    # confidenza e' applicata dall'host sull'identità restituita dal provider
    # (``services.identification.confident``), quindi mai raggiunta senza un
    # provider usable.
    #
    # ATTENZIONE: ``is_available()`` di un provider di identificazione NON
    # deve MAI dipendere da
    # ``identification_enabled`` — se lo facesse, "esiste un provider usable"
    # sarebbe falso ogni volta che il toggle e' spento, e accendere
    # ``identification_enabled`` (che richiede appunto un provider usable)
    # diventerebbe impossibile. ``is_available()`` di un provider consulta
    # solo le sue risorse e la sua config, mai il toggle.
    _entry("identification_enabled", "bool", False, GROUP_IDENTIFICATION,
           "Audio identification", "Turns on identification by fingerprint (needs a configured provider).",
           requires=(requires_provider_category("identification"),)),
    _entry("identification_confidence_threshold", "float", 0.90, GROUP_IDENTIFICATION,
           "Confidence threshold", "The lowest score at which a fingerprint match is accepted automatically.",
           minimum=0.0, maximum=1.0, step=0.01,
           requires=(requires_provider_category("identification"),)),
    # requires_setting("identification_enabled"): il call site generico
    # (workers/tasks.py::_should_run_anti_mislabel) richiede
    # "config.anti_mislabel_enabled and config.identification_enabled", così
    # l'anti-mislabel rispetta il toggle globale di identificazione senza che
    # un provider lo legga.
    _entry("anti_mislabel_enabled", "bool", False, GROUP_IDENTIFICATION,
           "Post-download anti-mislabel",
           "After the download, checks that the audio matches the requested title/artist (needs identification).",
           requires=(requires_provider_category("identification"), requires_setting("identification_enabled"))),
    _entry("dedup_enabled", "bool", False, GROUP_IDENTIFICATION,
           "Library dedup", "Turns on per-track deduplication (keeps the best quality)."),
    _entry("dedup_prefer_lossless", "bool", True, GROUP_IDENTIFICATION,
           "Prefer lossless", "For the same track, lossless always beats lossy."),

    # ----- Library sync -----
    # L'intervallo di "sync_all_users_saved_tracks" e' ora un routine (vedi
    # GROUP_ROUTINES / core/routines.py: routine.sync_saved_tracks.*) —
    # non piu' una voce a se' qui.
    # requires_setting("sync_provider"): confermato in
    # app/workers/maintenance.py::verify_full_sync — "sync_name =
    # sync_name or config.sync_provider; if not sync_name: return {'status':
    # 'error', ...}" prima di consultare timeout/interval del probe.
    _entry("playlist_max_tracks", "int", 500, GROUP_PLAYLISTS,
           "Tracks per playlist",
           "The most tracks one playlist may hold, own or followed. Past it no track can be added, a longer playlist cannot be followed, and a followed playlist that grows past it stops following its source until you raise this.",
           minimum=1, maximum=10000, step=10),
    _entry("full_sync_probe_timeout_seconds", "int", 120, GROUP_LIBRARY_SYNC,
           "Full-sync probe timeout (s)",
           "How long to wait for the test file to appear in the sync provider before concluding.",
           minimum=10, maximum=1800, step=5, requires=(requires_setting("sync_provider"),)),
    _entry("full_sync_probe_interval_seconds", "int", 5, GROUP_LIBRARY_SYNC,
           "Probe poll interval (s)", "How often to check again whether the test file is there.",
           minimum=1, maximum=60, step=1, requires=(requires_setting("sync_provider"),)),

    # ======================= area: system =======================
    # ----- Auth -----
    # fail_safe: mentre lo store non è mai stato letto con successo, il
    # default di catalogo (False) renderebbe ogni richiesta anonima admin
    # (vedi routes/deps.py::get_current_user) — fail-open. fail_safe=True
    # chiude quella finestra: nessun accesso finché lo store non è leggibile.
    _entry("auth_enabled", "bool", False, GROUP_AUTH,
           "Authentication", "Require sign-in to use the app.",
           fail_safe=True,
           guard_on=(True, _authentication_may_turn_on),
           confirm_on=(False, "Without authentication anyone who can reach this address "
                              "can use and configure everything, as an administrator.")),
    # fail_safe esplicito benché uguale al default: documenta l'intento (se
    # in futuro il default cambiasse, questa riga non lo seguirebbe da sola).
    _entry("registration_open", "bool", True, GROUP_AUTH,
           "Open registration", "Allow new accounts to register.",
           fail_safe=False),
    # System scope, closed by default: a new account out of a provider's sign-in
    # is something an admin opens on purpose (core/provider_login.py).
    _entry(provider_login.POLICY_SETTING_KEY, "enum", provider_login.DEFAULT_POLICY, GROUP_AUTH,
           "New accounts from sign-in with a provider",
           "What happens when someone signs in with a provider account that no user has linked. Whoever linked it "
           "from their own session always signs in. Refuse: nothing is created. Waits for an administrator: an "
           "account is created and stays inactive until you activate it in Users. Active account: it is created "
           "and the person is signed in at once. The account is always a regular user, never an administrator, "
           "and is never matched to an existing account by name or email. Mind the limits of the provider: some "
           "services cap the number of users of an app in development mode.",
           options=provider_login.POLICIES,
           fail_safe=provider_login.DEFAULT_POLICY),
    _entry("token_expiry_buffer", "int", 60, GROUP_AUTH,
           "Token expiry buffer (s)", "Seconds before expiry at which a token is renewed.",
           minimum=0, maximum=600, step=5),

    # ----- Ricerca -----
    _entry("search_default_limit", "int", 25, GROUP_SEARCH,
           "Results per provider", "The most results asked of each provider (a fallback when the provider has no limit of its own).",
           minimum=1, maximum=100, step=1),
    _entry("search_provider_budget_seconds", "float", 5.0, GROUP_SEARCH,
           "Search budget (s)", "The longest wait for the providers as a whole: a slow one does not block the search (partial results).",
           minimum=1.0, maximum=30.0, step=0.5),
    _entry("enrichment_budget_seconds", "float", 4.0, GROUP_SEARCH,
           "Enrichment budget (s)", "The longest a response (search, track, album, artist) spends enriching itself with the other providers and with availability in the sync provider: when it runs out the response goes out with what it has, and a provider that fails is skipped for the rest of the request.",
           minimum=0.5, maximum=30.0, step=0.5),
    _entry("search_stream_enrich_workers", "int", 8, GROUP_SEARCH,
           "Stream enrichment workers", "Availability lookups in the sync provider run in parallel while the results are enriched.",
           minimum=1, maximum=32, step=1),
    # NIENTE requires_setting("sync_provider") qui: letto
    # app/services/enrichment.py::_enrich_with_stream_url, il TTL è
    # consultato per OGNI provider in ``registry.all_sync()`` — TUTTI i sync
    # provider REGISTRATI, non solo quello selezionato dall'impostazione
    # "sync_provider". Un deployment con un sync provider installato ma non
    # ancora scelto come attivo eserciterebbe comunque questo path: dichiarare
    # il requisito sarebbe falso.
    _entry("sync_availability_cache_ttl_seconds", "int", 180, GROUP_SEARCH,
           "Sync availability cache (s)", "How long to cache the 'available in sync' outcome of a track, so the lookup is not repeated.",
           minimum=0, maximum=3600, step=10),

    # ----- Reconciliation -----
    _entry("delegation_webhook_enabled", "bool", True, GROUP_RECONCILIATION,
           "Delegation webhook", "Accepts push notifications from external download providers (e.g. a webhook of the external system)."),
    _entry("delegation_poll_interval_seconds", "int", 120, GROUP_RECONCILIATION,
           "Delegation poll interval (s)", "How often to poll the state of a delegated download again (the fallback to the webhook).",
           minimum=15, maximum=3600, step=5),
    # requires_setting("sync_provider"): governano solo la propagazione del
    # like al sync provider (i marcatori PendingLike con ``sync_provider``,
    # vedi workers/maintenance.reconcile_like): senza un sync provider attivo
    # il reconciler non ha nulla su cui agire.
    _entry("like_reconcile_interval_seconds", "int", 60, GROUP_RECONCILIATION,
           "Like reconciliation interval (s)",
           "Wait before the first new attempt of the like on the sync provider until the track is indexed; it doubles at each attempt, up to an hour.",
           minimum=15, maximum=3600, step=5, requires=(requires_setting("sync_provider"),)),
    _entry("like_reconcile_max_age_hours", "int", 6, GROUP_RECONCILIATION,
           "Like reconciliation expiry (hours)",
           "Past this age a like not yet propagated to the sync provider is given up (the track never appeared in the sync).",
           minimum=1, maximum=168, step=1, requires=(requires_setting("sync_provider"),)),
    _entry("delegation_max_age_hours", "int", 12, GROUP_RECONCILIATION,
           "Delegation max age (h)",
           "Hours of real observation (polls the external system answered) without an outcome, after which a delegated download is marked as failed. Skipped polls and polls with no answer do not count.",
           minimum=1, maximum=168, step=1),
    _entry("delegation_max_wait_hours", "int", 72, GROUP_RECONCILIATION,
           "Delegation maximum wait (h)",
           "After this time from the dispatch, even without enough answered polls (external system unreachable, polls skipped), a delegated download is closed as failed but stays retriable.",
           minimum=1, maximum=720, step=1),
    # L'intervallo dello sweep periodico (workers.maintenance.sweep_delegations)
    # e' ora un routine (vedi GROUP_ROUTINES / core/routines.py:
    # routine.sweep_delegations.*), dinamico — non piu' letto una volta sola
    # all'avvio di beat.
    _entry("delegation_webhook_token", "string", "", GROUP_RECONCILIATION,
           "Webhook token", "Secret token that external systems include to authenticate push notifications.",
           secret=True, required=False),
    _entry("public_base_url", "string", "", GROUP_RECONCILIATION,
           "Musizeer public URL",
           "The URL external systems reach Musizeer at (e.g. http://100.x.y.z:8000), to register the webhooks automatically. It must be reachable FROM that system, not from the browser: on the same Docker network use an internal URL (e.g. http://frontend).",
           required=False),
) + _download_request_settings() + _routine_settings()


# Indice per lookup O(1).
_BY_KEY: dict[str, SettingDef] = {s.key: s for s in CATALOG}


def get_def(key: str) -> SettingDef | None:
    return _BY_KEY.get(key)


def provider_order_settings() -> tuple[SettingDef, ...]:
    """The settings that ORDER the providers of a category: every ``list`` that declares a
    ``provider_category``. Their stored value is a preference (empty, partial or out of date);
    what readers use is the effective order (``services/provider_order.py``). Driven by the
    declaration, never by a key name."""
    return tuple(s for s in CATALOG if s.type == "list" and s.provider_category)


def catalog_defaults() -> dict[str, Any]:
    """{key: default} — i seed usati da ConfigManager. Unica sorgente dei default."""
    return {s.key: s.default for s in CATALOG}


def fail_safe_defaults() -> dict[str, Any]:
    """{key: fail_safe} — solo le voci che dichiarano un ``fail_safe``. Letto
    da ``ConfigManager`` per la finestra "store mai letto con successo"."""
    return {s.key: s.fail_safe for s in CATALOG if s.fail_safe is not _NO_FAIL_SAFE}


def public_taxonomy() -> dict[str, Any]:
    """Metadati dichiarativi di aree e gruppi (label, descrizione, area di
    appartenenza), nell'ORDINE ESPLICITO di visualizzazione: aree secondo
    AREA_ORDER, gruppi raggruppati per area secondo GROUPS. Il frontend legge
    questo invece di tenere una propria mappa hardcoded (stesso principio
    delle label di provider, già lette da GET /providers).

    I gruppi di provider (uno per provider registrato) non compaiono qui:
    appartengono sempre all'area "providers" (vedi GROUP_AREAS) ma la loro
    label è quella del provider stesso, esposta da GET /providers — mai
    duplicata qui, che significherebbe cablare un nome di provider nel core.
    """
    return {
        # label_key: chiave stabile con cui la UI traduce; label resta il
        # testo di default.
        "areas": [
            {"key": a, "label_key": f"settings.areas.{a}", "label": AREA_LABELS[a]}
            for a in AREA_ORDER
        ],
        "groups": [
            {
                "key": g.key, "label_key": f"settings.groups.{g.key}", "label": g.label,
                "description_key": f"settings.group_descriptions.{g.key}", "description": g.description,
                "area": g.area,
            }
            for g in GROUPS
        ],
    }
