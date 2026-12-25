# P1 #4093 / P0 #8766 — Capture privée d'une session GUI

## Utilisation

```sh
cifereca --capture
cifereca --capture --capture-format zip --capture-dir "$HOME/Downloads"
cifereca --capture --capture-format txt --capture-dir "$HOME/Downloads"
```

`cifereca --capture-format zip|txt` choisit le format, avec **`zip` par
défaut**. `--capture-dir` ou `--capture-format` sans `--capture`, une valeur
inconnue ou une option dupliquée sont refusés avec un code fermé. La commande
sans option et `--trace` seul conservent leur
comportement : **aucun export automatique**. Lors de la fermeture de
`--capture`, le niveau Python du logger `cifereca` est également restauré
(`DEBUG` uniquement pendant cette invocation), y compris en cas d'échec GUI,
pour ne pas laisser de journalisation plus verbeuse dans un processus réutilisé.

Sans `--capture-dir`, le dossier de destination est fourni par
`src/cifereca/install_paths.py::downloads_dir()` (XDG user-dirs.dirs, y
compris noms localisés et espaces ; repli `~/Downloads`). La destination doit
**déjà exister**, être un répertoire et ne pas traverser de symlink.
Un fichier de contrôle privé et exclusif est créé, écrit (un octet) puis
immédiatement supprimé **avant l'ouverture Core**, afin de détecter une
destination non inscriptible, y compris restrictions effectives et stockage
plein. Le test n'accorde aucune garantie contre un changement de droits ou
un disque plein **après** son exécution : l'export final conserve ses propres
gardes atomiques et son erreur fermée. Aucun repli silencieux vers un autre
dossier si elle est inutilisable ; erreur `capture_directory_unavailable`.

L'export `cifereca-capture-YYYYMMDD-HHMMSS-<aléa>.zip` ou `.txt` est produit
automatiquement après `app.run()`, sur fermeture normale ou interruption
`KeyboardInterrupt` traitée. Le mode TXT ne crée **aucun ZIP intermédiaire**.
Création locale atomique O_EXCL, fichier 0600, aucun remplacement. Un chemin
`capture_zip: ...` ou `capture_txt: ...` est affiché sur stderr ;
`capture_export_failed` si la publication échoue. Un dépassement du budget TXT
produit `capture_text_size_limit` et `capture_text_zip_recommended`, sans
fichier partiel.

## Périmètre exact

### Membres sources communs

- `logs/journal.jsonl` : copie brute, **par handler de cette instance**,
  activée avant les premiers événements applicatifs et terminée après le
  message d'arrêt. Aucun scan du journal du jour ni des rotations ; les
  événements antérieurs/postérieurs et des autres instances sont exclus par
  construction. Quota de 32 Mio et 100 000 lignes, couverture `partial`
  en cas d'omission. Une exception non traitée pendant le démarrage GUI est
  conservée **avec sa traceback brute** dans ce journal privé (code
  `capture_runtime_failed`, sortie non nulle) ; le texte de l'exception
  n'est jamais imprimé par le miroir console Trace du mode `--capture`.
- Si le niveau Trace est désactivé à n'importe quel moment de la session,
  même s'il est réactivé avant la fermeture, le manifeste indique
  `trace_interrupted=true` et `http_coverage=partial`. Les échanges survenus
  pendant la désactivation ne peuvent pas être reconstruits.
- `http/index.json`, `http/bodies/*.bin` : snapshot RAM des transports HTTPX
  déjà instrumentés par Trace. Limites Trace inchangées ; aucune nouvelle
  requête HTTP, aucune modification des flux.
- `html/<exchange-ref>.html` : copies UTF-8 uniquement de réponses HTML
  réellement **lues en entier**. Gzip/zlib et charsets déclarés sont décodés
  sous limite de 2 Mio. Le corps transport original reste sous `http/bodies/`.
  Les projections non disponibles sont tracées dans `http/index.json`
  (`html_unavailable` avec raisons fermées), sans fabriquer de HTML.
- `manifest.json` : format `cifereca-capture-session/1`, instants UTC/local,
  identité de build, numéro de processus, `session_ref`, code sortie,
  couvertures/omissions, SHA-256 + taille de chaque membre non-manifeste.
- `README.txt` : consignes de confidentialité et limites.

`validate_capture_session(path)` contrôle hors réseau le format, les membres
et leurs empreintes, sans extraction des données.

### Projection texte unique `cifereca-capture-text/1`

Le mode `--capture-format txt` sérialise directement les mêmes membres préparés,
sans archive intermédiaire. Le fichier UTF-8 strict comprend un en-tête versionné
et son SHA-256, un manifeste JSON texte spécifique, puis les sections dans cet
ordre : README, journal, index HTTP, corps textuels requête/réponse, projections
HTML. Chaque section est lue par **longueur en octets et SHA-256** ; les lignes de
marquage ne servent jamais à détecter une fin à l'intérieur d'un contenu. Les
CRLF, l'Unicode et les faux marqueurs du journal ou du HTML sont préservés.
L'en-tête est réservé dans le fichier temporaire puis réécrit après recalcul des
tailles et SHA-256 pendant l'écriture ; aucune publication n'a lieu avant ce
contrôle.

- Les corps ne sont inclus que s'ils sont complets, textuels et strictement
  décodables. Gzip/deflate est borné ; un contenu déjà décodé par HTTPX n'est
  jamais décodé une seconde fois. Le charset déclaré, un BOM ou le repli UTF-8
  strict explicite `utf8_default` est enregistré. Le texte n'est ni reformaté ni
  normalisé. Une projection transcodée doit être lue avec les métadonnées de la
  section, notamment `source_charset` et `exported_charset=utf-8`.
- Un corps HTML et sa projection peuvent tous deux apparaître : aucune
  déduplication silencieuse. Les métadonnées conservent `exchange_ref`, côté,
  membre source, représentation transport, tailles et empreintes source,
  décodée et exportée.
- Les corps binaires, inconnus, partiels, indécodables ou hors budget sont omis
  avec une raison fermée dans `omissions`. Aucun Base64 et aucun
  `errors="replace"`. Les corps vides restent représentés par l'index sans
  dégrader la couverture. Les projections HTML déjà indisponibles dans la source
  restent dans `source_html_unavailable`.
- `capture_coverage` hérite du journal/Trace ; `text_coverage` mesure seulement
  les pertes de la projection texte. Une omission binaire rend donc le texte
  `partial` même si la capture source est `instrumented_only`.
- Journal, index, README ou manifeste source non UTF-8 strict : échec. Les
  plafonds TXT sont **128 Mio** pour le fichier, **8 Mio** pour l'en-tête et
  **8 Mio** par corps décodé/exporté, sans changer les limites Trace/ZIP. Un
  dépassement échoue avant publication et invite à utiliser le ZIP.

`validate_capture_text(path)` est une bibliothèque Core hors réseau, sans
nouveau point d'entrée installé. Elle vérifie bornage, ordre structurel,
identifiants uniques, longueurs, marqueurs exacts, UTF-8 strict des sections et
SHA-256, puis retourne un
verdict fermé (`status`, couvertures, compteurs, taille), jamais le contenu.
Le TXT ne remplace pas le ZIP pour la fidélité binaire, l'authenticité ou la
preuve d'une acquisition. La limite de taille réellement acceptée par Mistral
Vibe n'est **pas supposée** : la recette synthétique obligatoire #8766 doit la
qualifier avant toute promesse de profil de taille.

### Vérifier localement le ZIP sans relancer l'application

```sh
python3 -m cifereca.core.capture_session_export --validate '/chemin/vers/cifereca-capture-....zip' --json
```

La commande autonome (**classe F**) utilise uniquement le validateur Core
installé et lit le ZIP déjà présent : **aucun Core ouvert, aucun plugin,
aucune requête réseau et aucune écriture**. Sur succès, code retour `0` et
JSON fermé (`status=valid`, `coverage`, `members`, `format`). Sur erreur,
code retour `2`, `status=invalid`, `code=capture_archive_invalid` ; elle
n'affiche **jamais** le chemin, les headers, URLs, cookies, journaux, HTML,
ni les messages d'exception. Sans `--json`, verdict texte succinct.
La validation prouve la **cohérence interne** et les SHA des membres, pas
l'authenticité cryptographique d'un ZIP pouvant être reconstruit, ni la
réussite d'un emprunt ou d'une synchronisation. Ne pas communiquer le ZIP
brut en réponse au seul verdict « valid ».

**Limite de couverture :** le diagnostic documente les échanges HTTPX
instrumentés seulement, jamais les navigateurs externes ou transports
`requests`/`urllib`. Un ZIP ou TXT ne prouve pas qu'une ressource a été empruntée,
téléchargée, publiée ni indexée. Une fermeture brutale (SIGKILL, panne disque)
ne garantit pas d'export.

## Confidentialité

Le journal et les échanges sont **bruts**, susceptibles de contenir cookies,
SAML, tokens, URLs signées, HTML de compte, titres et données personnelles.
Aucune anonymisation implicite, aucun upload automatique. Le dossier
Téléchargements peut être synchronisé par une application tierce. Garder
l'export local et le vérifier soigneusement avant tout partage. Sous forme TXT,
la copie dans un outil d'IA augmente le risque de diffusion involontaire :
aucun envoi automatique n'est effectué par Cifereca. Les tests CI ne manipulent
que des données synthétiques.

## Contrôles / périmètre de réception

- Unité : début/fin exacts du handler, isolation d'autres journaux/processus,
  logs multi-lignes, quotas, ZIP/TXT et SHA, gzip/charset, HTML partiel, faux
  marqueurs, CRLF, Unicode, omissions, budgets, symlink, écrasement, échec
  d'écriture et lancement GUI simulé. Un lecteur de test indépendant relit les
  sections par longueurs, sans rechercher les marqueurs dans les contenus.
- Scénarios **GTK réels hors compte fournisseur** :
  `capture-session-gtk-1366` et `capture-session-text-gtk-1366` via le harnais
  existant `e2e/run.py --scenario ...`. Sous Xvfb, ils démarrent
  `cifereca --capture --no-plugins` sans format ou avec `--capture-format txt`,
  attendent une fenêtre GTK mappée, demandent sa fermeture normale avec
  `Gtk.Window.close()` et valident hors réseau le ZIP ou TXT 0600, sa structure
  et le journal de démarrage/arrêt. Le mode TXT vérifie aussi l'absence de ZIP.
  Les exports contenant des données brutes restent exclusivement dans un
  répertoire temporaire **détruit avant la publication CI** ; seuls des
  booléens et codes d'échec fermés sont exportés.
- **Reste une recette GTK + fournisseur HTTPX authentifié réel** :
  test d'une session d'interface avec recherche/emprunt/synchronisation
  puis fermeture, avec consentement et revue de confidentialité.
- **Recette utilisateur obligatoire #8766, distincte des gates CI** : joindre
  réellement un TXT synthétique à Mistral Vibe et confirmer son acceptation ainsi
  que la lisibilité des sections. Tant que cette confirmation est absente, ne
  pas la déclarer réussie. Aucune capture authentifiée sans revue préalable.
- Aucun changement aux contrats `--trace`, Browser Recorder, diagnostics
  journaliers et `cifereca-cli sync run --trace-export`. Pas de release
  automatique.
