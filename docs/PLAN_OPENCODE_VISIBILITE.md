# Mission OpenCode — Suivi des traitements médias

Implémente les lots 1 à 3 dans le dépôt Dashboard. Commence par lire `AGENTS.md`, `docs/QUALITY.md` et les fichiers concernés. Vérifie le diff initial et préserve le travail en cours. Livre une fonctionnalité utilisable, ses tests, les bundles reconstruits et la documentation. Travaille en local avec des données synthétiques, sans déployer ni appeler les services réels.

## Résultat attendu

Depuis n’importe quel panneau, ouvrir **Traitements**, repérer ce qui tourne ou demande une intervention, puis comprendre où le temps a été passé. Un traitement achevé reste consultable après disparition de son indicateur dans Torrents et après redémarrage, dans la limite de l’historique configuré.

La vue est en lecture seule. Conserver les protections et les comportements existants de pause, reprise, rangement, relance manuelle et scan Jellyfin. Ne déclencher aucune opération métier depuis la supervision. Reporter la carte d’accueil, les graphiques sur 90 jours, la cartographie des services et les notifications à des lots ultérieurs.

## Repères dans le dépôt

Les chemins Python et statiques ci-dessous sont relatifs à `torrent-panel/torrent_panel/`.

| Source | Rôle actuel |
|---|---|
| `routes/media_automation.py` | GET /api/media-workflows et relances existantes |
| `services/media_automation.py` | Création des entrées, historique JSON, clôture, sauvegarde et snapshot |
| `services/processing_progress.py` | Registre vivant par hash, étapes simultanées, durées et tentatives |
| `services/live.py` | Flux SSE partagé, rubrique torrents avec processing |
| `static/app.js` | Indicateur, filtre et détail par torrent. Un succès reste visible 15 secondes dans la liste |
| `main.py`, `static/console.js`, `static/stats.html` | Enregistrement et rendu des pages console |
| `services/monitoring.py` | Liens actuels vers #mediaAutomation à vérifier |

Avant de modifier le code, relever les valeurs réelles de `state`, `stage`, `status`, les conditions de publication et l’ordre des sauvegardes. Écrire des fixtures pour succès, échec partiel, interruption et deux passages du même torrent. Exécuter les tests ciblés avant et après modification.

## Lot 1 — Page Traitements en direct

### 1. Intégrer la page

- [ ] Ajouter la section console `processing`, la page `static/processing.html` et le préfixe `TORRENT_PANEL_PROCESSING_PUBLIC_PREFIX` par défaut `/processing-panel`. Reprendre le schéma de Stats dans `config.py` et `main.py`, y compris config.js, assets et redirection.
- [ ] Adapter `caddy/dashboard.conf` sur le modèle de Stats, sous la même authentification. Documenter la correspondance avec le préfixe choisi. Tester le chemin avec et sans slash.
- [ ] Ajouter « Traitements » à la navigation partagée dans `common/shell.py` et `common/js/navigation.js`. Vérifier les configurations des trois panneaux, la navigation mobile et les liens d’alertes. Utiliser les préfixes configurés, y compris pour les appels API.
- [ ] Enregistrer la page et un module JS dédié dans `torrent-panel/build.py`. Garder `console.js` comme point de raccordement. Utiliser le CSS partagé et les tokens existants, sans framework, CDN ou script inline.

### 2. Alimenter la vue

- [ ] Réutiliser les données de `media_automation.snapshot()`. Fournir une projection publique commune au chargement initial et au direct. Garder la compatibilité des consommateurs de GET /api/media-workflows. Si nécessaire, ajouter une route de lecture dédiée à la projection.
- [ ] N’exposer que les champs utiles au rendu. Exclure les chemins absolus, savePath brut, secrets, URL internes, traces et erreurs techniques. Afficher les chaînes distantes via textContent.
- [ ] Ajouter une rubrique SSE `processing` au mécanisme existant, demandée uniquement par cette page. Lire le registre en mémoire, sans appel à qBittorrent, rclone ou Jellyfin. Envoyer les changements d’état et une révision de l’historique. Recharger l’historique à changement de révision ou reconnexion. Ne pas retransmettre toute la liste à chaque seconde.
- [ ] Éviter les réponses obsolètes lors du chargement et des reconnexions. Garder les dernières données si le flux tombe, afficher « Données non actualisées » et l’heure de dernière synchronisation. Réutiliser la stratégie de reconnexion du client partagé.
- [ ] Faire avancer les chronomètres côté navigateur. Un seul minuteur par page, arrêté quand la page est masquée ou quittée. Ne pas annoncer chaque seconde aux lecteurs d’écran.

### 3. Afficher une liste lisible

- [ ] En tête, afficher « En cours », « Terminés », « À vérifier » et « Durée médiane ». Calculer les compteurs avant filtrage sur les traitements distincts chargés. Indiquer la fenêtre réelle. Pour la médiane, retenir les succès avec durée totale connue et afficher le nombre de mesures.
- [ ] Afficher d’abord les traitements actifs ou en attente, puis l’historique du plus récent au plus ancien. Chaque ligne présente le nom, l’état en texte, l’étape ou le motif court, la durée et l’accès au détail.
- [ ] Distinguer une automatisation désactivée, un historique vide, une recherche sans résultat, le chargement et une erreur réseau. Conserver l’historique consultable si l’automatisation est désactivée.

**Validation du lot** — Un traitement détecté apparaît sans recharger la page. Sa clôture produit une seule ligne historique. Deux onglets ne doublent pas les appels aux services distants. La liste Torrents conserve son comportement actuel.

## Lot 2 — Détail et chronologie

- [ ] Ouvrir un panneau latéral depuis une ligne, plein écran sur mobile. Garder le détail sélectionné et la position de défilement pendant les mises à jour. Gérer Échap, focus initial, confinement et retour du focus.
- [ ] Afficher les étapes réellement observées, les tentatives disponibles, les étapes simultanées, le motif d’arrêt et la prochaine action possible. Distinguer le rangement ignoré du résultat du scan Jellyfin. Une demande de scan acceptée ne prouve pas la disponibilité du média.
- [ ] Réutiliser `activeStages`, `stages`, `stageDurations`, `failedStage`, `reason` et les mesures de `organize`. Distinguer temps avant partage, temps en pause, durée du rangement et durée totale. Utiliser la durée globale mesurée, jamais la somme de branches parallèles. Signaler les estimations. Une durée absente vaut « Non mesurée », zéro reste une valeur valide.
- [ ] Pour les nouveaux traitements, enregistrer les transitions manquantes dans le registre avec début, fin et tentative si connue. Utiliser une horloge monotone pour les durées, UTC pour les dates et l’heure locale à l’écran. Borner la liste des événements par traitement et indiquer toute troncature. Une erreur de télémétrie ne doit jamais interrompre le traitement.
- [ ] Pour les anciennes entrées, présenter uniquement les étapes et durées disponibles, sans reconstruire de faux horaires. Conserver le rendu du détail existant dans Torrents.
- [ ] Proposer « Voir le torrent » si la cible est identifiable. Ne proposer « Ouvrir le dossier » que si une destination relative validée et une navigation compatible existent. Ne pas ajouter de bouton de relance dans cette version.

**Validation du lot** — Simuler deux étapes parallèles de 3 s et 4 s démarrant ensemble. La durée totale affichée pour cette séquence est de 4 s. Vérifier aussi un échec partiel, une étape ignorée et un historique sans métriques.

## Lot 3 — Historique persistant et filtres

- [ ] Conserver le stockage JSON existant et `TORRENT_PANEL_MEDIA_AUTOMATION_HISTORY_LIMIT` (60 entrées par défaut). Ne promettre aucune rétention en jours. Vérifier que les dernières mesures sont copiées puis sauvegardées après clôture, y compris en cas d’erreur.
- [ ] Identifier une exécution par son ID d’entrée. Le registre vivant est indexé par hash et peut publier avant création de l’entrée. Prévoir une identité provisoire stable puis une association explicite à l’ID, sans fusionner deux exécutions successives du même hash. Préserver la sélection lors de cette transition.
- [ ] Tester le sens de rétention. Les entrées sont insérées en tête avec insert(0), tandis que certaines lectures et écritures prennent la fin de la liste. En cas de réduction de limite, conserver les plus récentes. Lire les anciens fichiers sans migration destructive.
- [ ] Au redémarrage, distinguer les entrées interrompues des traitements réellement actifs. Ne jamais relancer un traitement pour reconstruire son historique.
- [ ] Ajouter les filtres « Tous », « En cours », « Terminés », « À vérifier », « Ignorés » et la recherche par nom. Inclure les échecs partiels et interruptions dans « À vérifier ». Donner priorité à une erreur sur une étape ignorée. Documenter les correspondances dans une fonction testée.
- [ ] Conserver filtres et sélection au rafraîchissement via paramètres d’URL pour les états et l’ID. Garder la recherche textuelle locale. Si l’entrée a expiré, afficher une explication et revenir à la liste.

**Validation du lot** — Après 65 traitements et un redémarrage avec la limite par défaut, les 60 plus récents restent visibles. Réduire ensuite la limite à 10 et vérifier les 10 derniers. Deux exécutions du même torrent gardent des chronologies distinctes.

## Vérifications et livraison

Utiliser Python 3.12 et Node 24 si disponibles. Exécuter depuis la racine après préparation de l’environnement selon le README.

```sh
.venv/bin/python torrent-panel/build.py
.venv/bin/python prowlarr-panel/build.py
.venv/bin/python cloud-panel/build.py
.venv/bin/python -m pytest common/tests torrent-panel/tests prowlarr-panel/tests cloud-panel/tests
node torrent-panel/tests/frontend_logic.test.js
node prowlarr-panel/tests/frontend_logic.test.js
node cloud-panel/tests/frontend_logic.test.js
node cloud-panel/tests/share_logic.test.js
node common/tests/api_client.test.js
node common/tests/live_stream.test.js
node common/tests/shell_contract.test.js
node common/tests/homepage_contract.test.js
node common/tests/ui_patterns.test.js
git diff --check
```

- [ ] Ajouter et exécuter des tests dédiés au traitement des événements, à la sérialisation, aux filtres, aux durées parallèles, aux doublons et à la reconnexion. Utiliser une horloge contrôlée pour les assertions temporelles.
- [ ] Vérifier la configuration Caddy et les préfixes personnalisés. Tester avec données simulées une coupure SSE, un nom très long, une valeur manquante et une entrée ancienne.
- [ ] Contrôler le rendu à 375, 768, 1024, 1440 et 1600 px, avec les références visuelles du dépôt. Vérifier clavier, contraste, mouvement réduit, cibles de 44 px et absence de débordement horizontal.
- [ ] Relancer les builds pour confirmer leur reproductibilité. Inclure les bundles et les fichiers générés attendus dans le diff. Mettre à jour README et les exemples de configuration.
- [ ] Résumer les fichiers modifiés, résultats, limites et étapes de déploiement. Ne pas committer ni pousser.

Attention au diagnostic initial du dépôt. Le Makefile cible deux anciens noms de tests Python. Exécuter les répertoires directement pour couvrir les quatre suites. Le test `test_lock_released_after_resume_confirmed_and_timings_exposed` a déjà échoué de manière intermittente. Signaler séparément toute reproduction, sans assouplir les assertions pour obtenir un résultat vert.
