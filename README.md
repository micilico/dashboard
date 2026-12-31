# Dashboard

Dashboard personnel auto-hébergé pour piloter qBittorrent, Prowlarr, Jellyfin,
rclone et un espace de fichiers depuis une interface unique. Les services
applicatifs restent liés à `127.0.0.1` et sont publiés uniquement par Caddy.
L'interface reste derrière HTTPS et `basic_auth` ; seuls les liens de partage
Cloud Panel munis d'un jeton non devinable sont accessibles sans ce login.

## Architecture

```text
Internet
  └─ Caddy
      ├─ /                  → Homepage      :3001
      ├─ /torrent-panel/   → Torrent Panel :3110
      ├─ /prowlarr-panel/  → Prowlarr      :3120
      ├─ /cloud-panel/     → Cloud Panel   :3130
      │                        (pages console: /activity, /storage-panel,
      │                         /media-panel, /health, /stats-panel,
      │                         /processing-panel)
                              │
            autossh ──────────┼─ qBittorrent :16141
                              └─ Prowlarr    :16124
            rclone FUSE ──────── /mnt/ultra-media
```

- `torrent-panel`, `prowlarr-panel` et `cloud-panel` utilisent FastAPI et un
  frontend HTML/CSS/JavaScript natif.
- `common/` contient les protections et primitives partagées : CSRF, limitation
  de débit, CSP, client API, gestion du focus et design system.
- Les conteneurs applicatifs sont non-root, en lecture seule, sans élévation de
  privilèges, avec un système de fichiers temporaire borné.
- Les secrets et URL internes restent exclusivement côté serveur.

## Démarrage

La page **Traitements** (`/processing-panel`, préfixe réglable via
`TORRENT_PANEL_PROCESSING_PUBLIC_PREFIX`) suit en lecture seule les
traitements médias : ce qui tourne en direct (topic SSE `processing`, sans
aucun appel aux services distants), ce qui demande une vérification et
l'historique persistant des workflows. Chaque traitement ouvre un détail
avec ses étapes observées, ses tentatives, ses durées mesurées (la durée
totale est globale : les étapes simultanées ne s'additionnent jamais) et le
motif d'arrêt éventuel. Le flux SSE `processing` ne diffuse que les lignes actives et une
`historyRevision` ; un changement de révision invite le client à relire
la projection complète. L'historique conserve les entrées les plus récentes
dans la limite `TORRENT_PANEL_MEDIA_AUTOMATION_HISTORY_LIMIT` (60 par
défaut) ; une entrée coupée par un redémarrage y figure comme interrompue,
sans jamais être relancée automatiquement. Aucune opération métier (pause,
rangement, relance, scan) n'est déclenchée depuis cette page. La vue
d'ensemble affiche une carte **Traitements** compacte (compteurs et
traitements récents ou à vérifier, liens vers le détail) alimentée par le
même snapshot, en lecture seule également.

La section **Performances des automatisations** de la page Statistiques
(24 h, 7 j, 30 j) agrège des métriques compactes persistées séparément
(`TORRENT_PANEL_AUTOMATION_METRICS_STATE_PATH`, rétention
`TORRENT_PANEL_AUTOMATION_METRICS_RETENTION_DAYS`, 90 jours par défaut) :
taux de réussite, médiane/P95/maximum du temps avant partage, de la pause,
du renommage, du rangement, du stockage rclone et de la durée totale, avec
les effectifs de mesures. Ces métriques ne contiennent ni chronologie ni
chemins et ne prolongent pas l'historique Traitements, qui reste borné en
nombre d'entrées.

La page Statistiques propose un classement des dix torrents ayant envoyé le plus
de données sur une période (aujourd’hui, 7 jours, 30 jours ou dates personnalisées).
Le suivi par torrent commence à la mise à jour : les anciens totaux ne permettent
pas de reconstituer ce classement. Les mesures sont conservées dans le fichier
de statistiques, y compris pour les torrents supprimés, pendant la fenêtre
`TORRENT_PANEL_STATS_HISTORY_DAYS` (60 jours observés par défaut).
La collecte continue sans navigateur connecté, toutes les
`TORRENT_PANEL_STATS_SAMPLE_INTERVAL_SECONDS` (60 s par défaut, minimum 15 s).
Les périodes correspondent aux journées du fuseau horaire du serveur ; les écarts
entre deux relevés sont attribués au jour du dernier relevé. Le classement porte
sur chaque torrent complet, sans ventilation par fichier dans un torrent.

Prérequis : Docker Compose, Python 3.12 et Node.js 24 pour le développement.

```bash
cp .env.example .env
cp torrent-panel/.env.example torrent-panel/.env
cp prowlarr-panel/.env.example prowlarr-panel/.env
cp cloud-panel/.env.example cloud-panel/.env
```

Renseigner les fichiers `.env` sans les versionner, puis :

```bash
docker compose build torrent-panel prowlarr-panel cloud-panel
docker compose up -d
docker compose ps
```

Les services écoutent localement sur les ports `3001`, `3110`, `3120` et
`3130`. La configuration Caddy de référence se trouve dans
[`caddy/dashboard.conf`](caddy/dashboard.conf).

### Import Gofile (Cloud Panel)

Le bouton **Lien Gofile** de Cloud Panel télécharge un partage `gofile.io`
(fichier, dossier ou arborescence, mot de passe optionnel) côté serveur dans un
dossier de transit `gofile/` du montage, puis confie le résultat au moteur de
rangement avec la même racine de bibliothèque que les torrents
(`qbittorrent/Films`, `qbittorrent/Series`, `qbittorrent/Jeux`,
`qbittorrent/Livres`). Le rangement n'est appliqué automatiquement que si le
plan est prêt sans conflit ; sinon les fichiers restent dans le dossier de
transit et la tâche se termine en « à vérifier ». La tâche d'arrière-plan
`gofile_import` (progression, annulation) est soumise via `POST /api/jobs` et
se configure avec les variables `CLOUD_PANEL_GOFILE_*` de
`cloud-panel/.env.example`. Le bouton **Lien direct** accepte en plus une URL
`http(s)` publique vers un fichier (`direct_import`, même transport `rclone`
resumable, même dossier de transit et même rangement) ; seules les adresses
publiques sont autorisées (redirections contrôlées, IP privées refusées) et
l’URL source reste un champ interne jamais renvoyé par l’API. La vue
**Téléchargements** de Cloud Panel (`GET /api/downloads`, flux SSE
`/api/downloads/events`, actions pause/reprise/annulation/retrait) affiche les
imports en cours avec vitesse, ETA, courbe de débit et historique ; les
téléchargements en mode `rclone` peuvent être repris après échec ou
redémarrage (le mot de passe éventuel d’un lien Gofile protégé est redemandé
et n’est jamais persisté).

Deux transports existent (`CLOUD_PANEL_GOFILE_UPLOAD_MODE`) :

- `rclone` (recommandé) : les octets Gofile sont pipés dans `rclone rcat`,
  qui les streame directement vers le remote (`CLOUD_PANEL_RCLONE_REMOTE`,
  ex. `ultracc:downloads`) en SFTP, via un `.part` distant renommé par
  `rclone moveto`. Aucun fichier n'est écrit sur le disque du VPS, ce qui
  permet les imports de plusieurs centaines de Go. L'image cloud-panel
  embarque rclone et la config hôte (`~/.config/rclone/rclone.conf`, chemin
  surchargeable via `RCLONE_CONFIG_PATH`) est montée en lecture seule dans le
  conteneur sur `/run/secrets/rclone_conf` (le fichier doit être lisible par
  `nobody`, p. ex. `chmod o+r`). `docker-compose.yml` fixe par défaut le mode
  `rclone`, le remote `ultracc:downloads` et l'API rc `http://172.17.0.1:5572`
  (surchargeables depuis l'environnement ou le `.env` racine). Après
  l'upload, `vfs/refresh` est appelé sur l'API rc locale
  (`CLOUD_PANEL_RCLONE_RC_URL`) pour que le montage voie les fichiers avant
  le rangement. Les gros fichiers servis en HTTP Range sont récupérés en
  blocs fixes (32 Mio par défaut) sur plusieurs connexions parallèles
  (`CLOUD_PANEL_GOFILE_PARALLEL_STREAMS`, défaut 4) puis réécrits dans
  l'ordre vers des chunks distants (`CLOUD_PANEL_GOFILE_REMOTE_CHUNK_BYTES`,
  défaut 1 Gio) sous `gofile/.partial/<downloadId>/`, avec une fenêtre
  mémoire bornée — un seul flux Gofile plafonne vers 25 Mo/s alors que le
  lien du VPS tient ~45 Mo/s. Une fois tous les chunks committés, le fichier
  final est assemblé par flux `rclone cat` → `rclone rcat`. En cas d'échec
  (ou de pause/interruption), les chunks committés sont conservés : la
  reprise via l'onglet **Téléchargements** de Cloud Panel ne récupère que
  les chunks manquants avant l'assemblage. L'espace distant utilisé atteint
  temporairement ~2× la taille du fichier pendant l'assemblage. Le mode
  `mount` reste sans reprise.
- `mount` (repli) : écriture dans le montage rclone. Le cache VFS conserve
  le fichier entier jusqu'à sa fermeture (l'upload ne démarre qu'après) :
  un fichier plus gros que `CLOUD_PANEL_GOFILE_MOUNT_MAX_FILE_BYTES`
  (défaut 4 Gio) est refusé pour ne pas remplir le disque du VPS.

Les téléchargements de gros fichiers servis par Cloud Panel (partages publics
et API) contournent aussi le montage FUSE : Cloud Panel entretient un petit
pool de démons `rclone serve http` locaux (`CLOUD_PANEL_RCLONE_STREAM_STREAMS`,
défaut 8, une connexion SSH persistante chacun) et proxifie chaque gros
téléchargement en **une seule requête Range** vers un démon choisi en
round-robin (les téléchargements simultanés se répartissent sur le pool). Un
démon sert une requête de 256 Mio à ~45 Mo/s, TTFB ~0,15–0,7 s. Repli sur un
`rclone cat` unique puis sur le montage FUSE si le pool échoue. Réglages `CLOUD_PANEL_RCLONE_STREAM_*`
dans `cloud-panel/.env.example`. Pour cela, `rclone override.conf` garde le
montage en `--vfs-cache-mode writes` (pas de cache lecture sur tmpfs, qui se
remplissait avec les films entiers en mode `full`) et les lectures via le pool
rclone.

### En-tête lisible des paquets PlayStation (`.pkg`)

Quand un fichier `.pkg` (PS4 ou PS5) est partagé depuis Cloud Panel, la page
publique du lien lit uniquement quelques kilo-octets de l'en-tête du paquet
(CNT/FIH ou LIH) et du `param.sfo` / `param.json` intégré, sans jamais lire ni
déchiffrer le fichier complet. Elle affiche ensuite un bloc lisible avec le
titre, le Title ID, le Content ID, la région, le type, la version, le système
minimum, le SDK et la nature du paquet (FPKG, OFC ou backport). Les paquets
retail chiffrés n'exposent que leur nature.

## Développement et qualité

```bash
make setup     # environnement Python et dépendances verrouillées
make build     # bundles CSS/JS et copie des polices auto-hébergées
make test      # tests backend et frontend
make audit     # audit des dépendances Python
make check     # build, compilation, tests et vérification des bundles
```

La CI exécute ces contrôles avec Python 3.12 et Node.js 24, puis construit les
trois images applicatives. Après toute modification frontend, les bundles
`static/dist/` doivent être reconstruits et versionnés.

Le contrôle de performance local est reproductible et n'appelle aucun service
configuré :

```bash
.venv/bin/python scripts/perf/dashboard_perf.py \\
  --iterations 5 \\
  --delay-ms 100 \\
  --output /tmp/dashboard-perf.json
```

Il compare le HEAD et le code courant avec les vrais composants de cache,
mutualisation et monitoring, puis mesure le rendu Chrome et les réglages
Caddy/Homepage/rclone. Le test SSE séparé `scripts/perf/live_integration.test.js`
charge les trois bundles réels dans Chrome. Les
figures locales ne constituent pas une mesure du VPS. La procédure de mesure
sur l'hôte, les cinq largeurs visuelles, le déploiement et le retour arrière
sont documentés dans
[`docs/PERFORMANCE_DEPLOYMENT.md`](docs/PERFORMANCE_DEPLOYMENT.md).

## Vérification locale

```bash
curl -I http://127.0.0.1:3110/healthz
curl -I http://127.0.0.1:3120/healthz
curl -I http://127.0.0.1:3130/healthz
curl -I http://127.0.0.1:3110/readyz
curl -I http://127.0.0.1:3120/readyz
curl -I http://127.0.0.1:3130/readyz
```

`healthz` vérifie le processus ; `readyz` vérifie aussi les dépendances
nécessaires. Une readiness en erreur est normale tant que les tunnels et le
montage ne sont pas actifs.

## Infrastructure

1. Copier [`autossh/autossh-ultra.service`](autossh/autossh-ultra.service) dans
   `/etc/systemd/system/` et son fichier d’environnement hors du dépôt.
2. Adapter [`rclone/override.conf`](rclone/override.conf) à la commande réelle
   du serveur en conservant l’API RC sur `127.0.0.1:5572`. Utiliser les
   rafraîchissements ciblés et ne pas redémarrer le montage périodiquement.
3. Adapter le domaine et le hash `basic_auth` dans
   [`caddy/dashboard.conf`](caddy/dashboard.conf), valider puis recharger Caddy.
4. Ne jamais exposer directement les ports applicatifs, les tunnels SSH ou
   l’API rclone RC.

## Sauvegardes et exploitation

Créer une archive horodatée des volumes applicatifs :

```bash
docker compose --profile tools run --rm backup
```

La destination locale est contrôlée par `DASHBOARD_BACKUP_DIR` et ignorée par
Git. La procédure de restauration, de déploiement et de retour arrière est
documentée dans [`docs/OPERATIONS.md`](docs/OPERATIONS.md). Les critères de
validation fonctionnelle, responsive et accessible sont dans
[`docs/QUALITY.md`](docs/QUALITY.md).

## Sécurité

- Caddy est le seul point d’entrée public.
- Les panels n’ont pas d’authentification applicative : ils reposent
  exclusivement sur le `basic_auth` de Caddy. Les ports applicatifs
  (`3110`, `3120`, `3130`, `3001`) doivent rester liés à `127.0.0.1` et ne
  jamais être exposés directement (firewall, port forwarding, IPv6).
- La route `/cloud-panel/download/<jeton>` est publique : le jeton généré,
  révocable et limité dans le temps fait office d'autorisation. Un mot de
  passe optionnel protège le contenu ; les tentatives sont limitées en débit
  (`CLOUD_PANEL_SHARE_RATE_LIMIT_*`). Les API et l'interface Cloud Panel
  restent protégées par `basic_auth`.
- Un lien de **dossier navigable** propose « Télécharger le dossier » sans
  archive : `share.js` utilise la File System Access API pour écrire
  l'arborescence dans un dossier choisi par le visiteur (progression,
  annulation), avec un repli « téléchargement multiple » sur les navigateurs
  non compatibles. Le cookie de mot de passe dure 12 h
  (`CLOUD_PANEL_SHARE_PASSWORD_COOKIE_SECONDS`) pour ne pas casser un long
  transfert. `/cloud-panel/static/share.js` et `/cloud-panel/static/dist/share.min.css`
  (bundle `tokens.css` + `share.css`) doivent rester dans la whitelist `basic_auth`
  de Caddy, comme `share.css` (conservé pour les visiteurs en cache).
- Toute mutation exige un jeton CSRF et passe par une limite de débit.
- La CSP interdit les scripts inline, les CDN et l’encapsulation.
- Les erreurs sont structurées et nettoyées avant de parvenir au navigateur.
- Les données runtime (`*.db`, WAL, sauvegardes) ne sont jamais suivies par Git.
- Les liens de partage Cloud doivent être considérés comme des secrets
  temporaires ; utiliser un mot de passe et une expiration courte pour les
  contenus sensibles.

Inter Variable est auto-hébergée sous licence OFL ; la licence est conservée
dans [`common/fonts/LICENSE.txt`](common/fonts/LICENSE.txt).
