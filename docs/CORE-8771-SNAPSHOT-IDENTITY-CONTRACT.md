# Core #8771 — contrat d'identité des photographies autonomes

## Objet

Ce document délimite l'admission des photographies autonomes dans l'Updater. Il n'active aucun appel productif et ne modifie ni `install_source`, ni `rollback`, ni les transactions legacy.

## Deux preuves non interchangeables

### Identité legacy complète

`_package_identity` et `_package_identity_at` décrivent tout le répertoire d'un package : chaque fichier, le pointeur `current.json`, toutes les versions présentes, y compris le layout legacy `versions/`.

Les transactions legacy existantes ont un contrat d'égalité exacte avant/après et de restauration complète. Une photographie `active_packages=True` ne satisfait pas ce contrat :

- elle exclut les versions historiques et les packages inactifs ;
- elle conserve un pointeur `previous` exact même lorsque les octets de cette ancienne version ne sont pas copiés ;
- sa matérialisation dans un répertoire vide prouve l'autonomie de la photo, pas l'égalité avec le store source complet.

Il est interdit d'affaiblir `_package_identity`, de tronquer ses `versions` ou ses `files`, ou de présenter une restauration active-only comme une restauration legacy réussie.

### Projection autonome active

La preuve autonome est portée par `active_packages`, `trees.plugins` et, lorsqu'elle est présente, `qualification`. Elle couvre exactement :

- les packages dont la version active est non nulle au moment de la capture ;
- les octets exacts de leur pointeur et de leur seule version active ;
- l'ensemble enabled et le graphe statique qualifié, sans preuve runtime tant que le smoke explicite n'a pas réussi.

Elle ne prouve ni la présence, ni l'absence, ni la conservation des packages inactifs et des historiques hors projection. `snapshot_legacy_packages_unsupported` reste un refus fail-closed tant que le layout `versions/` n'a pas de migration explicite.

## Conditions d'intégration Updater

Une future transaction autonome doit déclarer son propre schéma et sa portée de restauration. Elle ne doit pas réutiliser les champs legacy `before`/`after` comme s'ils était des identités complètes.

Avant tout cutover, les preuves suivantes sont obligatoires :

1. **Ensemble géré explicite.** La transaction énumère les packages qu'elle est autorisée à modifier. Toute restauration hors de cet ensemble est refusée.
2. **Pointeurs avant/après.** Chaque package géré, y compris initialement inactif ou absent, possède une preuve de pointeur avant et après. La projection active seule ne suffit pas pour annuler l'activation d'un package initialement inactif.
3. **Versions nécessaires.** Les octets de chaque version active à restaurer sont internes à la photo. Une référence `previous` sans octets ne doit jamais être présentée comme une version restaurable.
4. **Graphe enabled.** L'ensemble enabled avant/après et sa qualification sont liés à la photo et revérifiés après restauration.
5. **Préservation hors portée.** Les packages non gérés, historiques non déclarés, bibliothèques, profils, credentials, SQLite et données utilisateur ne sont ni supprimés ni implicitement restaurés.
6. **Détection de concurrence.** Les identités legacy complètes peuvent encore servir au contrôle avant/après tant que l'autorité legacy est active. Elles ne deviennent pas une dépendance de la photo après disparition de l'historique source.
7. **Refus conservateur.** Si le contrat exige une restauration complète du store et que les preuves ci-dessus sont absentes, la mise à jour est refusée avant mutation.

## Autorité de restauration par état

| État | Autorité unique | Interdiction |
| --- | --- | --- |
| Legacy `prepared`, `applying`, `restoring`, `rolling_back`, `restoration_incomplete` | Transaction legacy et copie complète existante | Ne pas router vers le moteur de photo autonome |
| Photo `pending`, `publishing`, `applied`, `smoke_pending`, `complete` | Transaction de matérialisation de la photo | Ne pas prétendre que ces états sont une transaction Updater complète |
| Migration | Aucune restauration implicite | Refuser toute opération legacy inachevée ; exiger un état terminal et une photo autonome qualifiée |

Une migration ne peut pas faire coexister deux moteurs capables de restaurer le même état. Le basculement d'autorité doit être un événement journalisé, après qualification, et non une conséquence d'un échec de copie.

## Recette minimale avant cutover

- Une photo active-only issue d'un store avec historique est refusée comme backup legacy, sans modification du store.
- L'activation d'un package initialement inactif est refusée si son pointeur avant n'a pas été capturé.
- Un pointeur `previous` vers des octets absents ne reçoit aucune preuve de restaurabilité.
- Une dérive du pointeur, de la version active, de l'ensemble géré ou enabled est refusée avant mutation.
- Les fichiers étrangers et hors portée restent intacts après succès, échec et reprise.
- Les crashs à chaque frontière sont rejoués avec une seule autorité de restauration par état.

Tant que ces preuves ne sont pas disponibles sur fixtures, `install_source` et `rollback` restent sur leur autorité legacy et la photo autonome reste un prototype isolé.

## Arbitrages utilisateur PU intégrés

- **PU signifie priorité utilisateur.** Les choix ci-dessous sont des inputs utilisateur explicites, pas une autorisation de déploiement ou de purge productive.
- Le contrat retenu est un **rollback actif fonctionnel** : la photo conserve les versions actives et les pointeurs nécessaires, sans promettre la restauration de l'historique.
- Pour chaque package explicitement géré, l'utilisateur a autorisé le **remplacement complet du répertoire de package** pendant le rollback sur fixtures. Les versions présentes dans la destination mais absentes de la photo sont donc supprimées, y compris pour un package actif avant et après la mise à jour. Un package redevenu inactif conserve seulement son pointeur projeté ; un package redevenu absent est supprimé.
- Cette autorisation ne s'étend à aucun package non géré, bibliothèque, profil, credential, SQLite ou donnée utilisateur. Une substitution par symlink ou un fichier non répertoire est refusée sans suppression.
- `_package_identity` reste inchangé. Les identités `before` projetées décrivent uniquement le contenu active-only de la photo ; elles ne sont jamais présentées comme les identités complètes legacy du store source. Les transactions legacy conservent leur autorité jusqu'à une migration explicite.
- L'utilisateur a choisi un **instantané technique exact de `plugins-state.json`** : octets, mode et présence/absence sont capturés, avec identité après pour détecter toute concurrence. Seule la racine `technical/plugins-state.json` est admise (64 Kio maximum) ; sa restauration utilise un temporaire épinglé et un renommage atomique. Aucun autre fichier de configuration, profil, credential, SQLite ou donnée utilisateur n'est inclus ou restauré. Les clés absentes que `PluginStateStore` complète par défaut restent acceptées ; les clés inconnues et types invalides sont refusés.
- **Choix PU « Refuser tant que absent »** pour l'installation initiale : tant qu'aucune installation fonctionnelle antérieure ne peut être photographiée, l'installation initiale reste legacy et exige une migration explicite après création d'un état fonctionnel. Aucun rollback vers un état absent n'est promis et aucune suppression initiale n'est autorisée par ce choix.

## Restauration Core isolée sur fixtures

`updater_snapshot_core_restore.py` restaure uniquement l'arbre `core` d'une photo qualifiée vers son chemin absolu d'origine. L'identité attendue après mise à jour comprend `(dev, ino)`, le mode racine et toutes les lignes SHA-256 ; une substitution par un arbre au contenu identique est donc refusée. Le stage est épinglé avant copie, puis publié par `renameat2(RENAME_NOREPLACE)` selon les frontières `work → stage`, `target → retired` et `stage → target`. La reprise inspecte les identités et ne recopie jamais un stage dont le renommage durable a déjà eu lieu.

L'ancien Core est conservé dans `retired` pendant le smoke exécuté au chemin absolu restauré. Il n'est supprimé qu'après validation structurelle avant/après le smoke et journal `complete`. Un smoke en échec ou une mutation pendant celui-ci passe en `verification_failed` et conserve les deux arbres. Le cleanup exige l'inode et l’inventaire exacts de l'ancien Core ; toute addition, substitution ou symlink est refusé sans suppression. Une opération non terminale reste protégée au-delà de 24 h, tandis qu'une nouvelle restauration refuse une photo expirée à la limite exacte.

Le journal schéma 2 accepte aussi une identité après explicitement absente : la photo recrée alors une release supprimée à son chemin d’origine, sans arbre `retired`, et refuse toute apparition concurrente de la cible. Les journals schéma 1 restent lisibles pour leur reprise fixture. Le cleanup peut être différé par `cleanup_deferred` afin qu’une transaction parente ne supprime l’ancien Core qu’après le smoke combiné Core/packages/configuration ; sa finalisation est idempotente.

La preuve technique `technical_config: {"exists": false}` représente l’absence initiale sans créer de répertoire. Si le fichier est apparu après la mise à jour, sa suppression est publiée par renommage vers le temporaire épinglé du journal, puis le temporaire est supprimé après vérification. Le smoke peut contrôler le fichier live `plugins-state.json` directement, sans inventorier ni modifier les autres fichiers du répertoire de configuration.

## Transaction parente sur fixtures

`updater_autonomous_transaction.py` coordonne une photo préparée avant activation, les identités compactes après mise à jour et les états `rolling_back → core_restoring → packages_restoring → links_restoring → smoke_pending`. Il délègue les mutations Core et packages/configuration à leurs moteurs existants, sans créer une seconde autorité de copie. Les empreintes couvrent le Core, chaque package géré, les lignes hors scope et les liens ; toute dérive est refusée avant mutation puis revérifiée entre les étapes et après le smoke.

Le timestamp `operation_started_at` protège toute la reprise active, y compris si le journal Core enfant n'existe pas encore. Les packages non gérés sont comparés par empreinte et conservés dans leur état après mise à jour, pas restaurés dans leur état avant. Le writer de launchers est rejoué de façon idempotente après interruption. Les états finaux vérifient à nouveau toutes les preuves sans réécrire le journal.

## Autorité explicite dans les appels Updater

`updater_autonomous_installer.py` ne s'active que sur un root portant le marqueur `autonomous-snapshot.json` **et** sur présentation de l'objet interne `AUTONOMOUS_FIXTURE_AUTHORITY` avec un adaptateur runtime explicite. Un marqueur absent conserve le chemin legacy ; un marqueur présent sans cette autorité refuse l'opération au lieu de réintroduire une seconde autorité. Les reconstructions et backups persistants sont refusés dans cette version fixture. L'update initial suit le choix PU « Refuser tant que absent ».

Les fixtures prouvent `install_source` puis `rollback`, la recréation d'un Core supprimé pendant l'update et la restauration automatique après échec plugin. Le cleanup legacy n'est pas appelé sur un root marqué.

Le journal parent schéma 2 ajoute les empreintes avant des packages, des lignes hors scope et de la configuration technique. Après interruption, `prepared` est terminé en `abandoned_before_activation` seulement si toutes les identités avant et les inodes de liens sont inchangés ; la release stagée reste pour la rétention. Un `applying` dont `current` pointe déjà sur la nouvelle release est capturé en `update_failed` puis restauré. Si `current` n'a pas été activé et que moindre preuve avant diffère, la reprise refuse l'état inconnu. `update_failed` conserve `operation_started_at` et reste protégeable au-delà de 24 h. Les journals schéma 1 appliqués restent utilisables pour un rollback, mais une reprise d'update sans preuves avant schéma 2 est refusée.

## Migration conservative et rétention

`migrate_legacy_fixture` refuse toute transaction legacy inachevée ou illisible avant de créer une photo. Il vérifie la photo par validation et matérialisation, compare les identités legacy complètes avant/après sans jamais les assimiler au contenu active-only, puis écrit le journal de migration avant le marqueur. Les historiques terminaux restent présents et leurs octets inchangés ; aucune purge legacy n'est effectuée. Les roots migrés refusent toute reprise legacy ultérieure.

`updater_autonomous_retention.py` évalue uniquement les photos référencées par les journals autonomes ou de migration. Les opérations `prepared`, `applying`, `update_failed`, de rollback ou en échec priment sur l'expiration. La limite est exactement `now - created_at >= 86400`, sans plancher de générations. Le writer est borné à 128 références, 16 photos, 2 Gio et 30 000 entrées par passe ; les orphelins et arbres étrangers ne sont pas balayés. Les références terminales reçoivent `photo_expired` avant suppression, ce qui rend le rollback expiré explicite et préserve la lecture des receipts finaux après collecte.

La suppression exige une photo valide, son inode épinglé et l'absence d'opération active revérifiée sous verrous updater/package/runtime. Un journal de rétention `planned → complete` rend reprise idempotente après interruption, y compris après suppression durable avant le receipt final. Postcommit et startup utilisent ce writer avec le reçu de maintenance borné existant ; ils n'appellent plus le GC legacy sur un root marqué.

## CLI et status

Le status autonome schéma 3 expose autorité, transaction courante, transactions incomplètes, candidat/expiration de rollback, migrations et plan de rétention. `observed` et `details` ne hachent pas les payloads ; `verify` compare explicitement les identités après enregistrées et labelise l'observation non verrouillée. `--retention-inspect` et `--retention-plan` utilisent le plan autonome read-only. Les maintenances et reconstructions legacy sont refusées sur un root marqué.

Les tests CLI passent l'autorité et l'adaptateur runtime uniquement par paramètres internes à `main` sur fixtures. Sans eux, un rollback marqué est refusé. Les installations GitHub/archives avec backup persistant restent refusées ; aucune activation productive n'est ouverte par ce raccord.
