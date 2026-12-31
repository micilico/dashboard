# AGENTS.md — Dashboard

## Vue d'ensemble

Dashboard personnel auto-hébergé agrégeant qBittorrent, Prowlarr, Jellyfin, rclone et un gestionnaire de fichiers cloud derrière un reverse proxy Caddy. Quatre services Docker + Homepage + infrastructure SSH/rclone sur un VPS ultra.cc, accessibles via un tunnel autossh.

## Architecture

```
Internet
  │
  ▼
Caddy (reverse proxy, basic_auth, HTTPS)
  │
  ├── /                    → Homepage        (127.0.0.1:3001, bridge Docker)
  ├── /cloud-panel/*       → cloud-panel     (127.0.0.1:3130, network_mode: host)
  ├── /torrent-panel/*     → torrent-panel   (127.0.0.1:3110, network_mode: host)
  ├── /prowlarr-panel/*    → prowlarr-panel  (127.0.0.1:3120, network_mode: host)
  ├── /activity/*          → torrent-panel
  ├── /storage-panel/*     → torrent-panel
  ├── /media-panel/*       → torrent-panel
  ├── /stats-panel/*       → torrent-panel
  ├── /processing-panel/*  → torrent-panel
  └── /health/*            → torrent-panel
```

### Flux réseau

- **autossh** : tunnel SSH persistant du VPS vers ultra.cc, exposant `127.0.0.1:16141` (qBittorrent) et `127.0.0.1:16124` (Prowlarr).
- **rclone** : montage FUSE `/mnt/ultra-media` avec `--rc` sur `172.17.0.1:5572` (pont Docker, voir `rclone/override.conf`).
- Homepage (bridge Docker) accède aux services via `host.docker.internal`.
- torrent-panel et prowlarr-panel (host network) accèdent aux tunnels via `127.0.0.1`.

## Stack technique

| Composant | Technologie | Détails |
|---|---|---|
| Homepage | `ghcr.io/gethomepage/homepage:v1.13.1` | Image Docker officielle, config YAML |
| torrent-panel | Python 3.12, FastAPI, httpx, uvicorn | Backend + frontend HTML/CSS/JS natifs |
| prowlarr-panel | Python 3.12, FastAPI, httpx, uvicorn | Backend + frontend HTML/CSS/JS natifs |
| cloud-panel | Python 3.12, FastAPI, httpx, uvicorn | Gestionnaire de fichiers pour montage rclone |
| common | Package Python (`dashboard-common`) | Utilitaires partagés : CSRF, rate limiter, CSP, CSS tokens |
| Caddy | Reverse proxy | basic_auth, HSTS, CSP, compression zstd/gzip |
| autossh | systemd | Tunnel SSH persistant |
| rclone | FUSE + rc | Montage distant avec API de contrôle locale |
| Monitoring | Sentry SDK (optionnel) | DSN via variable d'env |

### Dépendances Python (identiques pour les deux panels)

```
fastapi==0.139.2
httpx==0.28.1
starlette==1.3.1
uvicorn[standard]==0.35.0
sentry-sdk[fastapi]==2.42.0
```

## Structure des fichiers

```
dashboard/
├── docker-compose.yml          # Orchestration des 3 conteneurs
├── .env.example                # Variables globales
├── caddy/
│   └── dashboard.conf          # Configuration du reverse proxy
├── homepage/                   # Configuration Homepage (YAML)
│   ├── settings.yaml           # Thème sombre, langue FR
│   ├── services.yaml           # Cartes qBittorrent, Prowlarr, Jellyfin, rclone
│   ├── widgets.yaml            # Horloge, recherche, ressources disque
│   ├── bookmarks.yaml          # Vide par défaut
│   ├── custom.css / custom.js  # Personnalisations
│   ├── docker.yaml / kubernetes.yaml / proxmox.yaml
├── common/                     # Package partagé dashboard-common
│   ├── __init__.py             # Exports + resolve_css_imports()
│   ├── csrf.py                 # Protection CSRF (cookie + header + TTL)
│   ├── rate_limiter.py         # Limiteur de débit par clé
│   ├── security.py             # CSP stricte, error_detail()
│   ├── monitoring.py           # init_sentry()
│   ├── types.py                # ErrorDetail TypedDict
│   ├── css/                    # Design system partagé
│   │   ├── index.css           # Point d'entrée CSS (imports)
│   │   ├── tokens.css          # Variables CSS sémantiques
│   │   ├── base.css            # Reset et styles de base
│   │   ├── fonts.css           # Inter Variable
│   │   ├── utilities.css       # Classes utilitaires
│   │   └── components/         # Boutons, cartes, dialogues, formulaires, navigation, tableaux
│   └── js/
│       ├── api.js              # Client API partagé
│       └── focus-trap.js       # Piégeage focus pour dialogues
├── torrent-panel/
│   ├── Dockerfile              # Python 3.12-slim, user nobody
│   ├── build.py                # Concatène CSS/JS → static/dist/
│   ├── requirements.txt
│   ├── .env.example
│   ├── torrent_panel/
│   │   ├── main.py             # FastAPI app, middleware, routes statiques
│   │   ├── config.py           # Configuration via env
│   │   ├── models.py           # Modèles Pydantic
│   │   ├── qbittorrent.py      # Client qBittorrent
│   │   ├── preview.html
│   │   ├── routes/             # Endpoints API
│   │   │   ├── torrents.py     # CRUD torrents
│   │   │   ├── dashboard.py    # Vue d'ensemble, santé, stockage, activité, statistiques
│   │   │   ├── media_automation.py
│   │   │   ├── notifications.py
│   │   │   └── automations.py  # Règles d'automatisation
│   │   ├── services/           # Logique métier
│   │   │   ├── media_automation.py  # Gestion transfert → Jellyfin → rclone
│   │   │   ├── monitoring.py   # Checks santé, agrégation dashboard
│   │   │   ├── notifications.py
│   │   │   ├── automations.py
│   │   │   ├── relink.py       # Plan + application de réparation des torrents en fichiers manquants
│   │   │   ├── auto_relink.py  # Auto-réparation planifiée (env TORRENT_PANEL_AUTO_RELINK_ENABLED)
│   │   │   ├── stats.py        # Statistiques persistantes quotidiennes
│   │   │   ├── flows.py        # Flux serveur/page (HTTP, SSE, réseau hôte, rclone)
│   │   │   └── ratio_monitor.py # Surveillance du ratio UP/DL (seuil réglable)
│   │   └── static/             # Frontend
│   │       ├── index.html      # App principale (vues : home, torrents, prowlarr)
│   │       ├── app.js          # Logique principale
│   │       ├── app.css
│   │       ├── console.js      # Pages secondaires (activity, storage, media, health, stats)
│   │       ├── console.css
│   │       ├── activity.html / storage.html / media.html / health.html / stats.html
│   │       ├── css/            # Modules CSS (home.css, responsive.css, etc.)
│   │       └── dist/           # Bundles générés par build.py
│   └── tests/
│       ├── test_backend.py     # pytest
│       └── frontend_logic.test.js
├── cloud-panel/
│   ├── Dockerfile
│   ├── build.py
│   ├── requirements.txt
│   ├── .env.example
│   ├── cloud_panel/
│   │   ├── main.py             # FastAPI app, middleware, routes statiques
│   │   ├── config.py           # Configuration via env
│   │   ├── security.py         # Path traversal protection
│   │   ├── storage.py          # Logique fichiers (scandir, upload, download, opérations)
│   │   ├── routes/
│   │   │   ├── files.py        # Endpoints API (list, upload, download, mkdir, rename, delete)
│   │   └── static/
│   │       ├── index.html      # App principale
│   │       ├── app.js
│   │       ├── app.css
│   │       ├── css/
│   │       └── dist/
│   └── tests/
│       ├── test_backend.py
│       ├── frontend_logic.test.js
│       └── share_logic.test.js
├── prowlarr-panel/
├── autossh/
│   ├── autossh-ultra.service   # Unité systemd
│   └── dashboard-autossh.example
├── rclone/
│   └── override.conf           # Override systemd pour --rc
└── docs/
    └── mockups/                # Maquettes de référence
```

## Commandes

### Build

```bash
# Bundles CSS/JS (à exécuter après toute modification frontend)
python torrent-panel/build.py
python prowlarr-panel/build.py
python cloud-panel/build.py

# Reconstruction Docker
docker compose build torrent-panel prowlarr-panel cloud-panel
docker compose up -d
```

### Tests

```bash
# Backend Python (pytest)
pytest torrent-panel/tests/
pytest prowlarr-panel/tests/test_prowlarr_backend.py
pytest cloud-panel/tests/test_cloud_backend.py

# Frontend JS (node)
node torrent-panel/tests/frontend_logic.test.js
node prowlarr-panel/tests/frontend_logic.test.js
node cloud-panel/tests/frontend_logic.test.js
node cloud-panel/tests/share_logic.test.js
```

### Vérification

```bash
docker compose ps
docker compose logs -f torrent-panel prowlarr-panel cloud-panel
curl -I http://127.0.0.1:3110/healthz
curl -I http://127.0.0.1:3120/healthz
curl -I http://127.0.0.1:3130/healthz
```

## Sécurité — règles absolues

1. **Jamais exposer côté frontend ou dans les logs** : URL internes, mots de passe, cookies de session qBittorrent, clés API, passkeys, identifiants de connexion.
2. **Backend = seul point de contact** avec les services distants. Le frontend ne reçoit que des données sanitized.
3. **CSRF obligatoire** sur toutes les mutations (cookie httponly + header + TTL).
4. **Rate limiting** par type d'action (search, test, modify, grab pour Prowlarr ; global pour Torrents).
5. **CSP stricte** : `default-src 'self'`, pas de inline, pas de CDN, pas de frame.
6. **Headers** : HSTS, X-Content-Type-Options, Referrer-Policy, Permissions-Policy sur chaque réponse.
7. **basic_auth Caddy** : seule authentification exposée publiquement.
8. **Pas de framework frontend** : HTML, CSS et JavaScript natifs uniquement. Ne pas introduire React, Vue, Tailwind ou similaire.
9. **Pas de dépendance externe au runtime** : tout est self-hosted, y compris les polices (Inter Variable).

## Conventions de code

### Backend Python

- Python 3.12+, type hints partout, `from __future__ import annotations`.
- FastAPI sans docs OpenAPI (`docs_url=None, redoc_url=None, openapi_url=None`).
- Configuration exclusivement par variables d'environnement (`os.getenv`).
- Erreurs structurées : `{"code": str, "message": str, "recovery": str}`.
- Logging via `logging.getLogger(__name__)`, niveau par env.
- Docker : `USER nobody`, pas de root.

### Frontend

- HTML/CSS/JS natifs, pas de transpilation ni de bundler lourd.
- Build par concaténation via `build.py` (CSS : `resolve_css_imports` ; JS : jointure de fichiers).
- Bundles : `static/dist/app.min.css`, `static/dist/app.min.js`, `static/dist/console.min.js`.
- Cachebuster : `?v=BUILD` sur les ressources statiques.
- Configuration frontend via `window.__TORRENT_PANEL_CONFIG__` / `window.__PROWLARR_PANEL_CONFIG__` / `window.__DASHBOARD_CONSOLE_CONFIG__` servis par `/config.js`.
- Préfixes publics configurables (ex: `/torrent-panel`, `/prowlarr-panel`) pour tous les liens et montages statiques.

### CSS / Design system

- Tokens sémantiques dans `common/css/tokens.css` — aucune couleur en dur dans les composants.
- Palette : fond `#07080B`, surfaces `#101217`/`#151821`, accent indigo `#7C6CFF`, succès `#5EE6A8`, danger `#FF6B72`.
- Police : Inter Variable, graisses 400/500/600/700, `font-variant-numeric: tabular-nums` pour les données.
- **Échelle typographique tokenisée** (source de vérité : `common/css/tokens.css`) :

  | Token | Valeur | Équivalent / usage |
  |---|---|---|
  | `--fs-3xs` | 0.625rem | 10px |
  | `--fs-2xs` | 0.6875rem | 11px |
  | `--fs-xs` | 0.75rem | 12px |
  | `--fs-sm` | 0.8125rem | 13px |
  | `--fs-md` | 0.875rem | 14px |
  | `--fs-lg` | 1rem | 16px |
  | `--fs-xl` | 1.125rem | 18px |
  | `--fs-2xl` | 1.35rem | ~21.6px, titres de section |
  | `--fs-3xl` | 1.5rem | 24px |
  | `--fs-4xl` | 1.65rem | ~26.4px, valeurs de stats |
  | `--fs-h1` / `--fs-h2` | clamps | h1 / h2 |

- **Aucune valeur de `font-size` littérale en dehors de `tokens.css` — toujours `var(--fs-*)`.** Si une nouvelle taille est nécessaire : convertir en px (`rem × 16`), puis prendre le token le plus proche ; en cas d'égalité → token inférieur.
- Espacement : `padding`/`margin`/`gap` utilisent `var(--space-N)` — grille complète des multiples de 4 de 4 à 96 px (4/8/12/16/**20**/24/**28**/32/**36**/**40**/48/64/96 ; token `--space-N` créé dès qu'une valeur sert ≥ 3 fois, sinon valeur mappée au token le plus proche ; exception `--space-2: 2px`) ; valeurs px littérales interdites dans les CSS de composants.
- Rayons : `border-radius` utilise `var(--radius-hairline|micro|xs|sm|md|control|lg|xl|panel|2xl|card|hero|pill)` (2/3/6/8/10/12/14/16/18/20/24/32/999 px) ; valeurs px littérales interdites dans les CSS de composants.
- Breakpoints : 375, 768, 1024, 1440, 1600 px.
- Style : minimalisme sombre premium, pas de néon, pas de glassmorphism, pas d'emojis comme icônes.
- **Composant skeleton** (`common/css/components/skeleton.css`, en cours d'ajout) : classe `.skeleton` et variantes `.skeleton-text` / `.skeleton-card`, shimmer discret, `prefers-reduced-motion` respecté ; à utiliser au premier rendu des listes/grilles, avant l'arrivée des données.
- **Garde-fou design** : script `scripts/design_check.py` (règles couleurs/typographie/rayons/espacements, stdlib uniquement) exécutable via `make design-check`, destiné à rejoindre `make check` et la CI après finalisation ; les couleurs hex ne sont autorisées QUE dans `tokens.css`.

### Accessibilité

- Navigation clavier complète, focus visible 2-3 px.
- `aria-current="page"` uniquement sur l'entrée active.
- Icônes SVG avec `aria-label` ou `aria-hidden="true"` si décoratives.
- Contraste WCAG AA : 4.5:1 texte normal, 3:1 grand texte.
- `prefers-reduced-motion` respecté.
- Cibles interactives ≥ 44×44 px.
- Hiérarchie de titres séquentielle, un seul `h1` par page.

## APIs

### Torrent Panel (`/api/`)

| Méthode | Endpoint | Description |
|---|---|---|
| GET | `/api/torrents` | Liste des torrents |
| POST | `/api/torrents/add` | Ajouter un torrent/magnet |
| POST | `/api/torrents/pause` | Mettre en pause |
| POST | `/api/torrents/resume` | Reprendre |
| POST | `/api/torrents/delete` | Supprimer |
| GET | `/api/torrents/relink-preview` | Plan de réparation des torrents en fichiers manquants (lecture seule) |
| GET | `/api/torrents/relink-status` | Compteur léger (sans scan disque) des torrents à réparer : `missingFiles`/`error` + états pause (`pausedDL`/`stoppedDL`) + `savePath == racine de catégorie` |
| POST | `/api/torrents/relink` | Réparer les torrents manquants. `mode=category` (défaut UI) déplace le dossier vers sa catégorie (`Jeux`/`Films`/`Series`/`Livres`) en une opération puis `setLocation` + `Subfolder` ; `mode=in_place` réaligne qBittorrent sans déplacement. Recheck et pause (corps : `{hashes?: [], preview?: bool, recheck?: bool, mode?: "in_place"|"category"}`) |
| GET | `/api/torrents/organize-preview` | Prévisualiser le rangement Jellyfin coordonné à partir des fichiers connus par qBittorrent |
| POST | `/api/torrents/organize` | Ranger via qBittorrent (`renameFile` + `setLocation`), sans revérification par défaut (`TORRENT_PANEL_ORGANIZER_RECHECK_ENABLED`), pause conservée |
| GET | `/api/torrents/organize-status` | État des torrents en attente de reprise sécurisée après revérification |
| GET | `/api/dashboard` | Snapshot vue d'ensemble (inclut `processingSummary` carte Traitements compacte) |
| GET | `/api/health` | État de santé complet |
| GET | `/api/activity` | Activité récente |
| GET | `/api/storage` | Statistiques stockage |
| GET | `/api/stats` | Statistiques persistantes (volumes, disque, activité, ratio) + `automationPerformance` (24h/7j/30j, rétention 90 j) |
| GET | `/api/media-workflows` | Snapshot historique des workflows médias (rétrocompatible : ajouts additifs `processing.runId/entryId/events/...` et état `interrupted` au redémarrage uniquement) |
| GET | `/api/media-workflows/processing` | Projection publique lecture seule de la page Traitements (entrées sanitizées + runs provisoires actifs en mémoire) incluant `historyRevision` ; le topic SSE `processing` envoie une forme réduite `{enabled, activeItems, historyRevision, generatedAt}` (lignes actives et provisoires uniquement, mémoire uniquement, aucun appel distant) et les clients refont un GET complet quand `historyRevision` change |
| GET | `/api/data` | Flux serveur (qBittorrent, rclone, réseau hôte) et flux de la page (HTTP/SSE) |
| POST | `/api/stats/ratio-threshold` | Modifier le seuil du moniteur de ratio UP/DL |
| GET | `/healthz` | Liveness |
| GET | `/readyz` | Readiness (vérifie qBittorrent) |

### Prowlarr Panel (`/api/`)

| Méthode | Endpoint | Description |
|---|---|---|
| GET | `/api/overview` | Résumé connexion Prowlarr |
| GET | `/api/indexers` | Liste des indexers |
| POST | `/api/indexers/test` | Tester un indexer |
| POST | `/api/indexers/test-all` | Tester tous les indexers |
| POST | `/api/indexers/enabled` | Activer/désactiver un indexer |
| POST | `/api/search` | Rechercher des releases |
| POST | `/api/grab` | Récupérer une release via Prowlarr |
| GET | `/api/applications` | Applications connectées |
| GET | `/api/health` | Alertes système |
| GET | `/api/history` | Historique récent |
| GET | `/api/capabilities` | Capacités détectées |
| POST | `/api/discover` | Redétection des capacités |
| GET | `/api/session` | Token CSRF |
| GET | `/healthz` | Liveness |
| GET | `/readyz` | Readiness (vérifie Prowlarr) |

### Cloud Panel (`/api/`)

| Méthode | Endpoint | Description |
|---|---|---|
| GET | `/api/session` | Token CSRF |
| POST | `/api/jobs` | Tâche d'arrière-plan (`organize_preview`, `organize_apply`, `copy`, `gofile_import`, `direct_import`, …) |
| POST | `/api/jobs/{id}/cancel` | Annuler une tâche en cours (import Gofile compris) |
| GET | `/api/downloads` | Gestionnaire de téléchargements Gofile : actifs, historique, résumé (vitesse totale, restant) |
| GET | `/api/downloads/events` | Flux SSE des téléchargements (section `downloads`) |
| POST | `/api/downloads/{id}/pause` | Pause coopérative d'un import Gofile (chunks conservés) |
| POST | `/api/downloads/{id}/resume` | Reprise d'un import échoué/interrompu/en pause (mot de passe optionnel jamais persisté) |
| POST | `/api/downloads/{id}/cancel` | Annulation + purge des chunks/staging |
| POST | `/api/downloads/{id}/remove` | Retirer une entrée terminale de l'historique |
| GET | `/api/files` | Liste des fichiers (query: path, offset, limit, search) |
| GET | `/api/files/search` | Recherche récursive des noms (query: q, path, offset, limit) |
| POST | `/api/files/upload` | Upload fichier (streaming, conflit : rename/overwrite/skip) |
| GET | `/api/files/download` | Téléchargement fichier (query: path) — streaming 1 Mio, `Range`/`HEAD` supportés |
| GET | `/api/files/thumbnail` | Vignette WebP mise en cache pour la grille (query: path, w) |
| GET | `/api/files/content` | Contenu texte d'un petit fichier (query: path) |
| POST | `/api/files/write` | Écrire atomiquement un fichier texte |
| POST | `/api/files/mkdir` | Créer un dossier |
| POST | `/api/files/touch` | Créer un fichier texte vide |
| POST | `/api/files/rename` | Renommer fichier/dossier |
| POST | `/api/files/move` | Déplacer fichier/dossier (form: path, name, dest) |
| POST | `/api/files/copy` | Copier fichier/dossier (form: path, name, dest) |
| POST | `/api/files/delete` | Supprimer fichier/dossier (form: path, name, permanent) — vers corbeille par défaut |
| GET | `/api/files/trash` | Lister la corbeille |
| POST | `/api/files/trash/restore` | Restaurer un élément de la corbeille |
| POST | `/api/files/trash/empty` | Vider la corbeille |
| GET | `/api/files/properties` | Métadonnées détaillées (query: path) |
| POST | `/api/files/refresh` | Invalider le cache |
| POST | `/api/files/size` | Taille récursive d'un dossier |
| POST | `/api/files/sizes` | Taille récursive groupée |
| GET | `/healthz` | Liveness |
| GET | `/readyz` | Readiness |

### En-tête PKG sur la page de partage

Pour un partage de fichier `.pkg`, `cloud_panel/services/pkg.py` lit l'en-tête
CNT (`\x7fCNT`) ou l'enveloppe PS5 FIH/LIH et le `param.sfo` / `param.json`
intégré (lectures bornées : table des entrées, table des noms, métadonnées ;
cache mémoire par taille/mtime). La lecture tourne dans un worker unique et
la page n'attend jamais plus d'une seconde : si le montage FUSE est lent, la
page s'affiche sans le bloc et l'en-tête apparaît au chargement suivant. La page publique affiche alors un bloc
`pkg-block` (titre, Title ID, Content ID, région, type, version, système
minimum, SDK, nature FPKG/OFC/retail) avant le bouton de téléchargement. Le
fichier n'est jamais lu en entier ni déchiffré : un conteneur retail PS5
illisible n'affiche que « Retail (chiffré) ». Les partages de dossiers ne
parsent pas les `.pkg` qu'ils contiennent.

### Téléchargement d'un dossier partagé (sans archive)

Les liens « dossier navigable » (`/cloud-panel/download/<jeton>`) exposent :

- `GET /download/{token}?list=1[&path=...][&count=0]` : liste JSON d'un dossier
  (chemins relatifs au partage uniquement, tailles comprises) pour construire le
  plan de téléchargement ;
- `GET /download/{token}?path=...&dl=1&count=0` : fichier unitaire sans
  incrémenter le compteur ; le premier `list=1` compte l'opération une fois.

`static/share.js` (public, comme `share.css`) utilise la **File System Access
API** : le visiteur choisit un dossier parent, le script recrée le sous-dossier
du partage et streame chaque fichier dedans (progression + annulation). Aucun
ZIP ni temporaire serveur. Repli « téléchargement multiple » pour les
navigateurs sans `showDirectoryPicker` (fichiers à plat, sous-dossiers perdus).
La whitelist `basic_auth` de Caddy doit inclure `/cloud-panel/static/share.js`
et `/cloud-panel/static/dist/share.min.css` (bundle `tokens.css` + `share.css`
servi par la page publique ; `share.css` reste dans la whitelist pour les
visiteurs en cache).

## Variables d'environnement clés

### Globales (`.env`)

| Variable | Rôle |
|---|---|
| `HOMEPAGE_ALLOWED_HOSTS` | Domaines autorisés Homepage |
| `HOMEPAGE_VAR_QBITTORRENT_USERNAME/PASSWORD` | Widget Homepage |
| `HOMEPAGE_VAR_PROWLARR_API_KEY` | Widget Homepage |
| `HOMEPAGE_VAR_JELLYFIN_URL/API_KEY` | Widget Homepage |
| `TORRENT_PANEL_PORT` | Port écoute (défaut 3110) |
| `PROWLARR_PANEL_PORT` | Port écoute (défaut 3120) |
| `CLOUD_PANEL_PORT` | Port écoute (défaut 3130) |
| `SENTRY_DSN` | Monitoring (optionnel) |

### Torrent Panel (`torrent-panel/.env`)

| Variable | Rôle |
|---|---|
| `QBITTORRENT_URL` | URL qBittorrent (tunnel) |
| `QBITTORRENT_USERNAME/PASSWORD` | Authentification backend uniquement |
| `TORRENT_PANEL_MEDIA_AUTOMATION_ENABLED` | Automatisation médias |
| `TORRENT_PANEL_QBIT_SAVE_PATH` | Racine de téléchargement qBittorrent (ex `/home/micilico/downloads/qbittorrent`) — ancrage du relink |
| `TORRENT_PANEL_CLOUD_PANEL_API_URL` | URL interne du cloud-panel (défaut `http://127.0.0.1:3130`) |
| `TORRENT_PANEL_CLOUD_PANEL_INTERNAL_TOKEN` | Token partagé pour le renommage serveur→serveur (doit correspondre à `CLOUD_PANEL_INTERNAL_TOKEN`) |
| `TORRENT_PANEL_RCLONE_REFRESH_MODE` | `rc` = vfs/refresh via l'API rc locale (non destructif) ; `systemd` = restart explicite (opt-in) |
| `TORRENT_PANEL_JELLYFIN_LIBRARY_MAP` | Mapping catégories → IDs Jellyfin |
| `TORRENT_PANEL_JELLYFIN_API_URL/API_KEY` | Backend uniquement |
| `TORRENT_PANEL_STATS_PUBLIC_PREFIX` | Préfixe public page Statistiques (défaut `/stats-panel`) |
| `TORRENT_PANEL_PROCESSING_PUBLIC_PREFIX` | Préfixe public page Traitements (défaut `/processing-panel`) ; le bloc Caddy correspondant doit suivre si le préfixe change |
| `TORRENT_PANEL_LIVE_PROCESSING_INTERVAL_SECONDS` | Cadence du topic SSE `processing` (défaut 1 s, minimum 0.5 s) ; seuls les changements d'état actif ou de `historyRevision` sont diffusés (fingerprint) |
| `TORRENT_PANEL_AUTOMATION_METRICS_STATE_PATH` | Métriques compactes d’automatisation persistées (défaut `data/automation-metrics-state.json`) |
| `TORRENT_PANEL_AUTOMATION_METRICS_RETENTION_DAYS` | Rétention des métriques compactes d’automatisation (défaut 90 jours, distincte de l’historique Traitements limité en nombre d’entrées) |
| `TORRENT_PANEL_STATS_STATE_PATH` | Fichier d'état des statistiques (défaut `data/stats-state.json`) |
| `TORRENT_PANEL_STATS_HISTORY_DAYS` | Fenêtre d'historique en jours (défaut 60) |
| `TORRENT_PANEL_RATIO_MONITOR_STATE_PATH` | Fichier d'état du seuil de ratio (défaut `data/ratio-monitor-state.json`) |
| `TORRENT_PANEL_RATIO_ALERT_THRESHOLD` | Seuil initial du moniteur de ratio (défaut 10 ; réglable dans l'interface) |
| `TORRENT_PANEL_LIVE_MEDIA_INTERVAL_SECONDS` | Cadence du topic SSE `media` (défaut 30 s, minimum 15 s) — évite le polling Jellyfin toutes les 0,5 s |
| `TORRENT_PANEL_MONITOR_JELLYFIN_CACHE_TTL_SECONDS` | Cache du snapshot Jellyfin (défaut 30 s, minimum 30 s) |
| `TORRENT_PANEL_MONITOR_JELLYFIN_STATUS_CACHE_TTL_SECONDS` | Cache du check `/health` Jellyfin (défaut 30 s, minimum 15 s) |
| `TORRENT_PANEL_LIVE_DATA_INTERVAL_SECONDS` | Cadence du topic SSE `data` (défaut 2 s) |
| `TORRENT_PANEL_FLOWS_WINDOW_SECONDS` | Fenêtre glissante des métriques HTTP/SSE (défaut 60 s) |
| `TORRENT_PANEL_FLOWS_SAMPLE_LIMIT` | Nombre de points du graphique de débits (défaut 120) |
| `TORRENT_PANEL_FLOWS_HOST_INTERFACE` | Interface réseau à mesurer (défaut auto : route par défaut) |
| `TORRENT_PANEL_AUTO_RELINK_ENABLED` | Auto-réparation planifiée des torrents en fichiers manquants (défaut `false`) |
| `TORRENT_PANEL_AUTO_RELINK_INTERVAL_SECONDS` | Intervalle de l'auto-réparation en secondes (défaut 3600) |
| `TORRENT_PANEL_ORGANIZER_RECHECK_ENABLED` | Revérification qBittorrent après « ranger la bibliothèque » (défaut `false` ; `true` pour la réactiver) |
| `TORRENT_PANEL_AUTO_ORGANIZE_ENABLED` | Rangement automatique des torrents qui viennent de se terminer (défaut `false`). Nouveaux téléchargements uniquement (aucun rattrapage), aucune suppression/corbeille, inventaire du montage obligatoire, déplacement confirmé par qBittorrent (et fin de recheck éventuelle) avant reprise en partage forcé vérifié (`forceStart`) ; en cas de doute le torrent reste en pause. Jamais relancé depuis un retry manuel du workflow média. Le rangement manuel reste inchangé (pause conservée) |
| `TORRENT_PANEL_AUTO_ORGANIZE_VERIFY_TIMEOUT_SECONDS` | Délai max de confirmation du déplacement qBittorrent / fin de recheck avant reprise (défaut 180) |
| `TORRENT_PANEL_AUTO_ORGANIZE_VERIFY_POLL_SECONDS` | Cadence de vérification du déplacement et de la reprise forcée (défaut 0.5, min 0.1) |
| `TORRENT_PANEL_AUTO_ORGANIZE_RESUME_TIMEOUT_SECONDS` | Délai max de confirmation du partage forcé après reprise (défaut 30) |
| `TORRENT_PANEL_AUTO_ORGANIZE_INVENTORY_RETRY_DELAY_SECONDS` | Attente avant l'unique retry borné (refresh + inventaire forcé) quand les fichiers restent invisibles dans le plan (défaut 1) |
| `TORRENT_PANEL_AUTO_ORGANIZE_TARGETED_INVENTORY_ENABLED` | Inventaire ciblé sur les dossiers du torrent plutôt que complet (défaut `true`) |
| `TORRENT_PANEL_AUTO_ORGANIZE_ADAPTIVE_POLL_ENABLED` | Sondage adaptatif des vérifications du rangement automatique (défaut `true`) |
| `TORRENT_PANEL_AUTO_ORGANIZE_PREPARE_CONCURRENCY` / `TORRENT_PANEL_AUTO_ORGANIZE_RCLONE_CONCURRENCY` / `TORRENT_PANEL_AUTO_ORGANIZE_INVENTORY_CONCURRENCY` | Concurrences bornées du rangement automatique (défauts 3 / 2 / 2, bornes 1..8) : préparation des entrées, appels rclone, inventaires |
| `TORRENT_PANEL_AUTO_ORGANIZE_PREANALYSIS_ENABLED` / `TORRENT_PANEL_AUTO_ORGANIZE_PREANALYSIS_THRESHOLD` | **Non opérationnel** : pré-analyse pendant le téléchargement non implémentée (défaut `false`, seuil 0.95 borné 0.5..1.0) — ces variables n'ont aucun effet tant que la fonctionnalité n'est pas développée |
| `TORRENT_PANEL_AUTO_ORGANIZE_MANIFEST_INDEX_ENABLED` | **Non opérationnel** : index incrémental des manifestes non implémenté (défaut `false`) — aucun effet ; le snapshot ciblé par torrent (sans index) est le comportement actuel |
| `TORRENT_PANEL_MEDIA_AUTOMATION_POLL_SECONDS` / `TORRENT_PANEL_MEDIA_AUTOMATION_DEBOUNCE_SECONDS` / `TORRENT_PANEL_MEDIA_AUTOMATION_JELLYFIN_DELAY_SECONDS` | Détection des fins de téléchargement (défauts 2 / 0.5 / 0) : le suivi de traitement est publié dès la détection dans le topic SSE `torrents` (`processing`, par hash) et dans `GET /api/torrents` |
| `TORRENT_PANEL_MEDIA_AUTOMATION_HISTORY_LIMIT` | Entrées d'historique conservées (défaut 60, minimum 10) : les plus récentes (tête de liste) survivent aux redémarrages et aux réductions de limite. Les entrées non terminales relues au démarrage sont marquées `interrupted` (« À vérifier »), jamais relancées pour reconstruire l'historique |

### Relink des torrents (réparation sans re-téléchargement)

Le cloud-panel « rangement » déplace les contenus vers des dossiers organisés
sous la racine de téléchargement qBittorrent (`qbittorrent/Films/Movie (2021)`,
`qbittorrent/Series/Show/Saison 1`) et peut renommer les fichiers. qBittorrent,
pointé sur la racine ou un dossier trop haut, ne retrouve plus rien → 0 % →
re-téléchargement.

La réparation (`services/relink.py`) est **indépendante des catégories
qBittorrent** :
- Scanne `TORRENT_PANEL_MEDIA_MOUNT_PATH` (défaut `/mnt/ultra-media`, monté `:ro`)
  sous la racine `TORRENT_PANEL_QBIT_SAVE_PATH` (ex `/home/micilico/downloads/qbittorrent`).
- Indexe basename + taille des fichiers (cache TTL 60 s).
- Localise le dossier réel de chaque torrent : basename exact → nom du dossier
  préservé (`contentPath`) → similarité floue de nom de dossier → matching par
  taille seule (les fichiers renommés gardent leur taille).
- Réparation ciblée (un ou quelques hashes, bouton « Réparer l'emplacement ») :
  un **fast path** vérifie `qbittorrent/<nom>` et `qbittorrent/<catégorie>/<nom>`
  avec `scandir`, sans parcours récursif. Le scan complet n'est utilisé qu'en
  repli. Le nom du dossier racine est déduit du manifeste qBittorrent
  (`Blue Prince/…` → `Blue Prince`) pour ne pas le confondre avec le nom
  d'affichage du torrent.
- Deux modes :
  - `category` (défaut UI) : déplace le dossier vers sa catégorie
    (`qbittorrent/Jeux/Blue Prince`) en **une seule opération** cloud-panel,
    puis `setLocation` + `setContentLayout("Subfolder")` + recheck. Si le
    contenu est déjà dans la catégorie, aucun déplacement.
  - `in_place` : pointe qBittorrent vers l'emplacement réel sans déplacer de
    fichier (le dossier est seulement renommé si nécessaire).
- **Réorganise** (via l'API interne cloud-panel `internal-arrange-batch`, qui a
  l'accès écriture) pour que le contenu finisse dans `<catégorie>/<nom exact du
  torrent>/` avec les fichiers aux noms exacts attendus par qBittorrent :
  - fichier dans un sous-dossier (`Films/Movie (2021)`) → **renommer** le
    dossier `Movie (2021)` → nom du torrent, puis renommer les fichiers ;
  - fichier **directement dans** la catégorie (`Films/`) → **jamais renommer**
    `Films` : `mkdir Films/<nom du torrent>/` puis `move` des fichiers dedans
    (renommés si besoin).
- Applique : **pause → opérations fichiers → setLocation(parent) →
  setContentLayout("Subfolder") → recheck**. Le contenu se retrouve donc dans
  `<parent>/<nom exact du torrent>/` avec les bons noms de fichiers.
  Les torrents **restent en pause** pour vérification manuelle avant reprise.

Candidats au relink (`build_relink_plan`, sans sélection explicite) :
`missingFiles`/`error`, états pause `pausedDL`/`stoppedDL` (fichiers déplacés
mais re-téléchargement en cours), ou `savePath` à la racine qBittorrent ou dans
un sous-dossier direct (`qbittorrent/Films`, `qbittorrent/Series`).
`GET /api/torrents/relink-status` reproduit ce critère sans scan disque (léger)
pour alimenter le bouton « Réparer les fichiers manquants (N) ».

### Cloud Panel (`cloud-panel/.env`)

| Variable | Rôle |
|---|---|
| `CLOUD_PANEL_MOUNT_PATH` | Chemin du montage rclone (défaut `/mnt/ultra-media`) |
| `CLOUD_PANEL_INTERNAL_TOKEN` | Token interne serveur→serveur (renommage relink depuis le torrent-panel) |
| `CLOUD_PANEL_RATE_LIMIT_CALLS` | Limite d'appels (défaut 40) |
| `CLOUD_PANEL_RATE_LIMIT_SECONDS` | Fenêtre de temps (défaut 60) |
| `CLOUD_PANEL_CSRF_TOKEN_TTL_SECONDS` | Durée de vie du token CSRF (défaut 43200) |
| `CLOUD_PANEL_SHARE_PASSWORD_COOKIE_SECONDS` | Durée du cookie après mot de passe d'un lien partagé (défaut 43200 = 12 h) |
| `CLOUD_PANEL_SHARE_LIST_RATE_LIMIT_CALLS` | Listes JSON de dossiers partagés par fenêtre (défaut 600) |
| `CLOUD_PANEL_SHARE_LIST_RATE_LIMIT_SECONDS` | Fenêtre du limiteur de listes de dossiers (défaut 60 s) |
| `CLOUD_PANEL_DOWNLOAD_CHUNK_SIZE` | Taille des lectures de téléchargement (défaut 1 Mio) |
| `CLOUD_PANEL_DOWNLOAD_STREAM_LIMIT` | Transferts simultanés sur le pool dédié (défaut 6) |
| `CLOUD_PANEL_RESOLVE_CACHE_TTL` | Durée du cache de résolution de chemin (défaut 15 s) |
| `CLOUD_PANEL_THUMBNAIL_WIDTH` | Largeur des vignettes de grille (défaut 320 px) |
| `CLOUD_PANEL_THUMBNAIL_CACHE_DIR` | Dossier du cache de vignettes (défaut `<tmp>/cloud-panel-thumbs`) |
| `CLOUD_PANEL_THUMBNAIL_MAX_SOURCE_BYTES` | Taille maximale d'une image source (défaut 64 Mio) |
| `CLOUD_PANEL_THUMBNAIL_CONCURRENCY` | Encodages de vignettes simultanés (défaut 3) |
| `CLOUD_PANEL_GOFILE_ENABLED` | Active le bouton « Lien Gofile » et la tâche `gofile_import` (défaut true) |
| `CLOUD_PANEL_GOFILE_TOKEN` | Jeton de compte Gofile optionnel (vide = compte invité mis en cache) |
| `CLOUD_PANEL_GOFILE_STAGING_PATH` | Dossier de transit relatif au montage, hors arbre qbittorrent (défaut `gofile`) |
| `CLOUD_PANEL_GOFILE_LIBRARY_ROOT` | Racine de la bibliothèque cible du rangement auto (défaut `qbittorrent` ; vide = dossiers médias à la racine du montage) |
| `CLOUD_PANEL_GOFILE_AUTO_ORGANIZE` | Rangement automatique après téléchargement si le plan est prêt (défaut true) |
| `CLOUD_PANEL_GOFILE_MAX_FILE_BYTES` | Taille maximale par fichier en octets (0 = illimité) |
| `CLOUD_PANEL_GOFILE_UPLOAD_MODE` | Transport des fichiers : `mount` (écriture dans le montage, cache VFS sur le disque du VPS) ou `rclone` (flux direct `rclone rcat` vers le remote, sans copie locale ; recommandé). Défaut `mount` dans le code ; `docker-compose.yml` fixe `rclone` par défaut pour le déploiement VPS (surchargeable) |
| `CLOUD_PANEL_GOFILE_MOUNT_MAX_FILE_BYTES` | Mode `mount` uniquement : refus des fichiers plus gros que cette limite en octets (défaut 4 Gio, 0 = désactivé). En mode `mount`, rclone n'uploade un fichier qu'à sa fermeture : tout le fichier doit tenir dans le cache VFS / le disque du VPS |
| `CLOUD_PANEL_RCLONE_BIN` | Binaire rclone utilisé en mode `rclone` (défaut `rclone`, fourni par l'image cloud-panel) |
| `CLOUD_PANEL_RCLONE_CONFIG` | Config rclone passée à `--config` (dans Docker : `/run/secrets/rclone_conf`, bind-mount lecture seule de `${RCLONE_CONFIG_PATH:-/home/debian/.config/rclone/rclone.conf}` ; le fichier hôte doit être lisible par `nobody`) |
| `CLOUD_PANEL_RCLONE_CACHE_DIR` | Dossier `--cache-dir` de rclone (dans Docker : `/tmp/rclone`, tmpfs) |
| `CLOUD_PANEL_RCLONE_REMOTE` | Préfixe distant équivalent à `CLOUD_PANEL_MOUNT_PATH` (ex. `ultracc:downloads`) ; obligatoire en mode `rclone` et pour les téléchargements directs (sans défaut dans le code ; `docker-compose.yml` fournit `ultracc:downloads` par défaut) |
| `CLOUD_PANEL_RCLONE_STREAM_ENABLED` | Active les téléchargements directs par `rclone cat` pour les gros fichiers sous le montage (défaut true ; nécessite `CLOUD_PANEL_RCLONE_REMOTE` ; `false` = lecture via FUSE uniquement) |
| `CLOUD_PANEL_RCLONE_STREAM_MIN_BYTES` | Taille minimale (octets, défaut 16 Mio) du fichier/plage demandée pour utiliser `rclone cat` ; en dessous, lecture via le montage FUSE |
| `CLOUD_PANEL_RCLONE_STREAM_BUFFER_SIZE` | Tampon `--buffer-size` de `rclone cat` pour un téléchargement direct (défaut 32M) |
| `CLOUD_PANEL_RCLONE_STREAM_STREAMS` | Nombre de démons `rclone serve http` locaux (une connexion SSH persistante chacun) ; chaque gros téléchargement est proxifié en une requête Range unique vers un démon en round-robin (défaut 8, borné 1..8 ; 1 = un seul `rclone cat`) |
| `CLOUD_PANEL_RCLONE_SFTP_CHUNK_SIZE` / `CLOUD_PANEL_RCLONE_SFTP_CONCURRENCY` | Réglages SFTP facultatifs de `rclone rcat` (vides = défauts rclone 32Ki / 64 ; mesurés suffisants pour ~46 Mio/s) |
| `CLOUD_PANEL_RCLONE_CONTROL_TIMEOUT_SECONDS` / `CLOUD_PANEL_RCLONE_FINISH_TIMEOUT_SECONDS` | Timeouts des commandes rclone courtes (`moveto`, `deletefile`, `purge` ; défaut 30 s) et du flush final après fermeture de stdin (défaut 600 s) |
| `CLOUD_PANEL_RCLONE_RC_URL` | API rc locale de rclone pour `vfs/refresh` après un upload direct (défaut `http://127.0.0.1:5572` ; sur le VPS `http://172.17.0.1:5572`, pont Docker) |
| `CLOUD_PANEL_GOFILE_WT_SECRET` | Secret du jeton de site Gofile (`wt.obf.js`), à surcharger si Gofile le fait tourner |
| `CLOUD_PANEL_GOFILE_TIMEOUT_SECONDS` | Timeout des appels API/téléchargements Gofile (défaut 30 s) |
| `CLOUD_PANEL_GOFILE_CHUNK_SIZE` | Taille des blocs de téléchargement Gofile (défaut 1 Mio) |
| `CLOUD_PANEL_GOFILE_LOG_INTERVAL_SECONDS` | Intervalle des lignes de log `gofile_speed` (défaut 5 s, minimum 1 s) |
| `CLOUD_PANEL_GOFILE_PARALLEL_STREAMS` | Mode `rclone` uniquement : nombre de connexions HTTP Range parallèles pour un même fichier (défaut 4, borné 1..8 ; 1 = flux unique). Le lien est sondé (`Range: bytes=0-0`) et retombe en flux unique si Gofile ignore Range |
| `CLOUD_PANEL_GOFILE_PARALLEL_CHUNK_SIZE` / `CLOUD_PANEL_GOFILE_PARALLEL_QUEUE_CHUNKS` | Taille d'un bloc Range (défaut 32 Mio, min 256 Kio ; mesuré ~28 Mo/s à 32 Mio contre ~15 Mo/s à 8 Mio à cause de la latence de démarrage de chaque requête) et fenêtre de blocs réclamés non encore écrits (défaut 8, borné 1..64, toujours ≥ streams) : les workers récupèrent des blocs fixes en parallèle et le consommateur les écrit dans l'ordre ; mémoire bornée à (window + streams) × chunk (~384 Mio par défaut) |
| `CLOUD_PANEL_GOFILE_PARALLEL_MIN_BYTES` | Taille minimale d'un fichier pour tenter le téléchargement segmenté (défaut 64 Mio) |
| `CLOUD_PANEL_GOFILE_RETRY_MAX_ATTEMPTS` | Tentatives par bloc/flux sur 429/5xx ou coupure réseau avant d'abandonner l'import (défaut 20) |
| `CLOUD_PANEL_GOFILE_RETRY_BACKOFF_SECONDS` / `CLOUD_PANEL_GOFILE_RETRY_MAX_BACKOFF_SECONDS` | Backoff exponentiel des retries Gofile, base 0,5 s plafonné à 30 s par défaut |
| `CLOUD_PANEL_GOFILE_RETRY_AFTER_MAX_SECONDS` | Plafond appliqué à l'en-tête `Retry-After` honoré par les retries (défaut 300 s) |
| `CLOUD_PANEL_GOFILE_REMOTE_CHUNK_BYTES` / `CLOUD_PANEL_GOFILE_PARTS_PATH` | Reprise des imports `rclone` : chunks distants committés (défaut 1 Gio) sous `gofile/.partial/<downloadId>/`, assemblés par `rclone cat` → `rcat` (pic distant ~2× la taille du fichier) |
| `CLOUD_PANEL_DOWNLOADS_STATE_PATH` / `CLOUD_PANEL_DOWNLOADS_MAX_ENTRIES` | État persistant du gestionnaire de téléchargements Cloud Panel (`data/downloads-state.json`, 100 entrées par défaut) |

### Prowlarr Panel (`prowlarr-panel/.env`)

| Variable | Rôle |
|---|---|
| `PROWLARR_URL` | URL Prowlarr (tunnel) |
| `PROWLARR_API_KEY` | Authentification backend uniquement |
| `PROWLARR_PANEL_RATE_LIMIT` | Limites par action : `search=20/60,test=20/60,...` |

## Design — références

- `DESIGN_INSTRUCTIONS.md` : cahier des charges complet du design premium.
- `MOCKUP_IMPLEMENTATION_INSTRUCTIONS.md` : instructions d'implémentation du mockup overview.
- `OVERVIEW_REDESIGN_IMPLEMENTATION_INSTRUCTIONS.md` : refonte visuelle complète (remplace les précédents pour la vue d'ensemble — pas de carte stockage, grille 3 métriques + Services 8/12 + Activité 4/12).
- `AI_FIX_INSTRUCTIONS.md` : corrections navigation, recherche torrents, santé SSH.
- Mockup de référence : `docs/mockups/overview-without-media-space.png`.

## Règles de modification

1. **Lire les fichiers concernés avant toute modification.**
2. **Ne jamais supprimer de fonctionnalité existante.**
3. **Ne jamais coder de secret, d'URL interne ou de donnée en dur.**
4. **Reconstruire les bundles après chaque changement frontend** (`build.py`).
5. **Exécuter les tests** (backend + frontend) avant de considérer une tâche terminée.
6. **Préserver les préfixes publics configurables** dans tous les liens.
7. **Les tokens CSS partagés sont la source de vérité** — pas de couleurs en dur dans les composants.
8. **Respecter l'échelle typographique et les tokens d'espacement/rayons** (`--fs-*`, `--space-*`, `--radius-*`) ; lancer `make design-check` après tout changement CSS.
9. **Validation visuelle obligatoire** : comparer le rendu navigateur aux mockups à 1600, 1440, 1024, 768 et 375 px.
10. **Pas de framework frontend** — HTML/CSS/JS natifs uniquement.
11. **Les erreurs API ne doivent jamais contenir de secret** — utiliser `error_detail(code, message, recovery)`.
