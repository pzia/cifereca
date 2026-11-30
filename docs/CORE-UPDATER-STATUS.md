# Updater — statut observé et audit explicite (#3205)

`cifereca-update --status` (ou `--json`) observe les pointeurs Core,
les identités de release enregistrées et les activations des packages liés à
la transaction courante. Il ne parcourt pas le contenu des versions plugins
et ne calcule aucun SHA de payload. `status_schema=2`, `mode=observed`,
`integrity.state=not_requested` : une observation n'est pas une preuve.
`transaction.package_count` compte les packages transactionnels, pas toutes
les versions historiques. `releases` et `release_retention` restent les
générations Core. `rollback_candidate_present` signifie présence du candidat,
pas validation de sa restauration.

- `--status --details` : ajoute l'inventaire des versions par package,
  limité aux répertoires directs et à l'ancien layout `versions/`, sans
  lecture ni hachage des payloads.
- `--status --verify` : appelle le moteur d'identité existant, calcule les
  SHA-256 des fichiers des packages de la transaction courante et compare
  les identités complètes au journal `after`. `integrity` expose couverture,
  nombre de fichiers hachés, packages comparés, différences, erreurs et durée.
  `match` signifie correspondance à ce journal, pas preuve de signature ni
  contrôle des octets du Core. `difference` inclut les modifications légitimes
  de l'historique (notamment rétention), et ne constitue pas à elle seule une
  preuve de corruption active. `unavailable` signale une référence absente,
  une lecture défaillante, une transaction non appliquée ou incomplète.
  L'observation est non verrouillée et n'est pas un reçu d'autorisation.
  Un audit sans correspondance complète renvoie un code non nul.
  Les identités et provenance Core restent des métadonnées observées.

Les consommateurs de `transaction.packages.*.files/sha256/versions` doivent
choisir explicitement `--verify` (ou `--details` pour les seules versions).
Le statut ne modifie aucun journal, pointeur, package, cache ni génération.
Une métadonnée d'activation spéciale (FIFO, symlink, fichier non régulier)
est refusée, sans attendre un producteur ni réparer le pointeur.
Les hashes aux points métier et la politique de rétention #5069 restent
inchangés. Le statut n'est ni une commande de réparation ni un GC.

## ZIP officiel complet (contrat candidat #8535)

Le producteur assemble les entrées Git du commit exact et les wheels
admises par le mécanisme de quarantaine existant. Le premier profil est
Linux x86_64 / Python 3.11, correspondant au runner de release actuel ;
les autres profils ne sont pas déclarés qualifiés par ce changement.
L'artefact est ajouté à la liste stricte de publication et aux vérifications
Sigstore existantes, sans nouvelle release déclenchée par ce changement.

Deux parcours publics :

```sh
cifereca-update /chemin/release.zip
cifereca-update --github main
```

Le ZIP et son bundle `<archive>.sigstore.json` doivent être présents côte
à côte (ou `--signature /chemin/bundle`). Cosign est requis. L'Updater
copie les deux fichiers dans un staging privé et vérifie la signature
Sigstore de ces octets avant extraction : issuer GitHub Actions, dépôt
pzia/cifereca et identité du workflow release.yml sur main ou tag v*.
Un digest fourni par `--expected-sha256` est une épingle supplémentaire,
jamais un substitut à la signature. L'inventaire exact des packages et
le reçu de construction du wheel sont vérifiés après authentification.
La provenance signée conserve le SHA du ZIP et le commit du Core.

Les appels internes historiques à `install_archive` sans signature restent
nécessaires aux snapshots et fixtures ; ils ne sont pas accessibles via
la CLI publique. Le gate synthétique utilise un digest produit localement
et ne constitue pas une preuve d'une signature officielle réelle. Le
workflow de release conserve la vérification cryptographique effective,
avant publication. La commande `--dry-run` n'exécute ni pip ni activation.
GitHub vérifie le HEAD réellement détaché contre le SHA résolu avant
admission des dépendances ; un SHA explicite ne peut pas être remplacé par
un autre SHA retourné par l'API.

Le test unitaire compare le coût de l'ancien travail d'identité à
la sortie CLI observée. Le gate full-install émet en plus
`UPDATER_STATUS_FIXTURE` directement sur stdout, hors pytest-xdist :
21 packages, 210 versions, 210 ZIP, 4431 fichiers (pointeurs inclus).
Il mesure les quatre appels CLI JSON sur la même fixture : ancienne
projection reconstituée par substitution de l'identité complète dans
le même statut, observation nominale, détails, audit. Il vérifie
zéro lecture de payload et aucun appel au moteur d'identité en nominal
et détails, ainsi que la couverture SHA intégrale en audit. Les
durées incluent l'enveloppe CLI et ne sont ni un chronométrage du
binaire historique exact, ni une mesure sur la machine utilisateur.
Aucun seuil temporel fragile ; l'identité du HEAD est portée par le run.

### Installation neuve sans updater préexistant

Préconditions : Python 3.11, venv/pip, Cosign de confiance et prérequis OS
GTK documentés. Après avoir vérifié **avec Cosign de confiance** le ZIP
officiel et son bundle sur une copie privée, extraire cette copie dans
un dossier temporaire privé. Dans ce dossier uniquement, créer un venv
de bootstrap et installer le wheel Core depuis sa wheelhouse signée,
sans réseau PyPI (`pip --isolated install --no-index --find-links
<dossier>/cifereca/offline-wheels cifereca==<VERSION>`). Utiliser alors
le `cifereca-update` de ce venv de bootstrap avec le ZIP et le bundle :
il revérifie la signature, l'inventaire et l'admission avant de créer le
runtime géré. Le venv de bootstrap n'est pas le runtime actif et peut
être supprimé après succès. Pas de second moteur d'installation.

La vérification initiale doit pinner l'identité officielle, sans
accepter un autre dépôt ou un workflow de PR :
```sh
cosign verify-blob release.zip --bundle release.zip.sigstore.json \
  --certificate-identity-regexp '^https://github\.com/pzia/cifereca/\.github/workflows/release\.yml@(refs/heads/main|refs/tags/v[0-9][A-Za-z0-9.+_-]{0,79})$' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  --certificate-github-workflow-repository pzia/cifereca
```

Le gate existant utilise un ZIP synthétique produit sur le SHA courant,
un venv bootstrap neuf, la restauration après échec injecté du vrai
enfant plugins, puis le vrai CLI installé avec `--github <SHA>` et
contrôle du reçu Core installé. Il nécessite l'accès GitHub au dépôt et
l'admission PyPI habituelle ; il n'utilise aucune donnée utilisateur.
La vérification de la signature officielle par le vrai CLI est aussi
exigée du workflow release **avant** mutation d'un draft, sans déclencher
ce workflow pour #3205. La validation synthétique ne se substitue pas à
cette vérification de publication.

## Retrait des interfaces historiques (#8536)

Le plugin de découverte et le broker de consultation sont retirés. Les
anciens packages désignés par la politique déclarative embarquée
`retired-plugin-packages.json` restent physiquement dans le magasin, avec leurs pointeurs
et octets ; le Core courant ne les charge plus, ne les inclut plus dans les
dépendances actives et refuse leur installation ou réactivation. Un retour
vers le Core historique conserve son comportement et les octets nécessaires.
Le marqueur `updater_public_paths.json` retire le wrapper autonome géré
`cifereca-update-dev` ; seuls les octets exacts de l'ancien wrapper sont
reconnus, les entrées utilisateur homonymes ne sont ni suivies ni supprimées.
Le child du nouveau Core sous lease héritée traite aussi la transition depuis
un ancien updater. Le binaire dans le venv, les appels Python internes et les
fixtures CI de snapshots partiels restent nécessaires ; ce n'est pas une
frontière de sécurité contre un utilisateur qui exécute du code dans son venv.
Les publications partielles et les anciens ZIP officiels autonomes ne sont
plus produits. Le workflow manuel de packaging de développement conserve
ses artefacts temporaires pour les usages de test et de packaging, pas pour
un parcours utilisateur supporté. Aucun historique de release n'est réécrit.

Le gate full-install vérifie aussi la migration d'un ancien package activé et
lanceur géré sur fixture : absence du runtime courant, octets et pointeur
inchangés, lanceur public absent, child venv présent après rollback et re-update.

## Progression des dépendances Python (#8537)

Dans le parcours Updater, les sous-phases fermées `pip_wheelhouse` (preuve locale),
`pip_resolve` (dry-run, acquisition éventuelle indissociable de pip), `pip_admit`
(vérification des candidats), `pip_install` (installation épinglée) et `pip_verify`
(vérification des exigences après installation) émettent RUNNING puis OK ou ERROR
avec durée observée. Une phase non exécutée ne produit pas de succès artificiel.
Les reprises contraintes du résolveur restent visibles ; les événements n’exposent
ni arguments, ni URL, ni sortie brute de pip. La politique de quarantaine, les
commandes et les budgets existants sont inchangés. Aucun téléchargement distinct
n’est déduit lorsque pip ne fournit pas cette mesure.
