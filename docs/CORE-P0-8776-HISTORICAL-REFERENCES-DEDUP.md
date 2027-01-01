# P0 #8776 — Historiques non bloquants et dédoublonnage canonique

**Arbitrage propriétaire : 01/01/2027.**
**Issue :** [#8776](https://github.com/pzia/cifereca/issues/8776).

> « On décide précisément que les historiques ne sont pas autorité bloquante. »

Le propriétaire a demandé l’implémentation de cette décision, ses conséquences sur
l’outillage et le dégel des fonctionnalités destructives concernées. Ce contrat
prévaut, pour ce seul périmètre, sur les vetoes historiques de #4496. Il ne
réouvre aucun autre chantier destructif.

## 1. Règle de gestion

Un historique d’acquisition ne bloque plus, **à lui seul**, l’adoption d’un
Placement legacy ou le dédoublonnage canonique :

- reçu absent ;
- ancien chemin de reçu différent du chemin actuel ;
- compte, credential ou connexion historique non revalidable ;
- projection `backup_items` terminée mais non reliable à une source active.

Ces enregistrements sont **conservés comme contexte**. Ils ne deviennent ni une
preuve de chemin, ni un droit, ni une origine provider nouvelle. Le SHA commun ne
crée aucun `OriginLink provider` ou `manual` et ne transmet aucun compte ou droit.

« Non bloquant » ne signifie ni « prouvé », ni « effacé », ni « actif ».

## 2. Classification des références

| Référence | Traitement #8776 |
| --- | --- |
| `SourceReference` / `OriginLink` | Conservés au niveau Artifact+identité ; jamais une autorisation de suppression ni une preuve de chemin. |
| `catalog_entries` | Référence opérationnelle : relocalisation transactionnelle vers le keeper ou refus. |
| `backup_items`, status `complete`, source exacte publiée et compte actif | Relocation du pointeur vers le keeper sans changer les autres champs. |
| `backup_items`, status `complete`, source/compte/SHA non revalidable | Projection historique conservée sans modification et sans veto autonome. |
| `backup_items`, autre statut terminal explicite | Projection historique conservée sans modification et sans veto autonome. |
| `backup_items`, status actif, non terminal ou inconnu | Blocage : le statut opérationnel n’est pas deviné. |
| `acquisition_ledger`, reçu `canonical.completed-delivery.v1` complet | Relocation seulement après validation stricte existante de la source, du reçu et des octets. |
| `acquisition_ledger`, historique legacy terminal explicite | Conservation sans modification et sans veto autonome. |
| Checkpoint actif, non terminal, illisible ou inconnu | Blocage. |
| Variantes, déclarations actives, entitlements et métadonnées opaques | Gardes existantes inchangées : relocalisation prouvée ou blocage. |

Un journal legacy terminal explicite porte `legacy_status` ou
`imported_from="backup_items"`. Les statuts terminaux reconnus sont :
`complete`, `error`, `failed`, `refused`, `cancelled`, `canceled`, `undone` et
`returned`. Ces statuts terminaux valent aussi pour `backup_items`, dont seul
`complete` peut être relocalisé après preuve exacte. `retryable_error`,
`attention_required`, `acquiring`, `pending`, `canonical_receipt_staged` et tout
statut inconnu ne sont pas présumés terminaux.

La classification est partagée par `acquisition_history_policy.py`, le preview,
le plan de références, les relinks et le garde destructif. Le mode #8776 est
explicite dans les appels canoniques ; les anciens appels conservent le garde
strict historique.

## 3. Adoption legacy

`adopt_verified_legacy_placement` n’exige plus un reçu terminé portant
exactement le chemin historique. L’admission exige toujours :

- le même Artifact et le même profil pour le candidat et le keeper ;
- deux chemins distincts, fichiers réguliers non symlink, SHA-256, taille et
  inodes revérifiés ;
- une source publiée unique correspondant au provider/edition du label legacy ;
- l’inventaire borné des références opérationnelles ;
- l’absence de checkpoint actif ou inconnu sur le chemin ;
- au commit, `confirmed=True`, le verrou d’acquisition réellement détenu, un
  jeton de revue frais et `BEGIN IMMEDIATE`.

Le commit efface seulement `placements.provider_id` et
`placements.source_item_id`. Il ne déplace aucun fichier et ne modifie ni reçu,
ni backup, ni catalogue, ni `SourceReference`, ni `OriginLink`. Le champ
public historique `completed_path_receipts` vaut désormais zéro : il ne mesure
plus une condition d’admission.

## 4. Dégel limité au canonical dedup

`canonical_dedup` ne consulte plus `maintenance.destructive_cleanup_enabled`
comme autorisation globale. L’arbitrage #8776 remplace ce verrou produit pour
ce parcours. La fraîcheur de configuration reste opposable : remplacement de
la configuration, changement de racine ou changement d’epoch invalident le plan
avec `ordinary_cleanup_plan_stale`.

Restent obligatoires :

1. preview read-only ;
2. préparation des références sans unlink ;
3. confirmation explicite et verrou partagé ;
4. revérification du profil, des octets, des inodes et des dépendances ;
5. tombstone `dedup_cleanup_pending` avant tout unlink ;
6. fsync, postcheck du keeper et reprise explicite idempotente.

Sont **hors dégel** : `delete_duplicate` et l’ancien writer fournisseur, les
suppressions USB, les variantes dérivées, les verrous ADEPT, les purges legacy,
et toute campagne réelle sur une bibliothèque utilisateur. Aucune Sync ne
déclenche une suppression.

## 5. Conséquences Organizer et Maintenance

Une paire présente dans un même profil, avec exactement un Placement canonique
et un Placement legacy sur le même Artifact, est classée
`candidate_review / legacy_adoption_required`. Elle est comptée dans la vue
« Doublons à vérifier » au lieu de disparaître dans un faux « 0 doublon ».

Cette classification est seulement une invitation à revoir la paire :

- aucun keeper n’est présélectionné pour cette paire tant que l’adoption n’a
  pas été confirmée ;
- aucun retrait n’est autorisé par la revue Organizer ;
- l’adoption puis le canonical dedup restent des opérations Core distinctes,
  avec leurs propres confirmations ;
- les groupes ambigus, multi-copies legacy ou sans paire canonique unique
  restent bloqués.

La contribution `maintenance.repair.legacy-adoption` (#8778) expose dans
Maintenance → Organisation la commande « Adopter les placements legacy ». Elle
filtre l’inventaire borné par le preview Core `legacy_adopt`, puis demande une
confirmation explicite. L’hôte revalide le plan sous le verrou partagé et le
plugin obtient un jeton Core frais pour chaque commit ; les jetons ne sont pas
stockés dans les facts Maintenance. Seuls les résultats `migrated`,
`changed == 1` et `removed_file is False` comptent comme adoptés.

La contribution `maintenance.cleanup.duplicates` reste une commande séparée,
activée par défaut et absente de `_MAINTENANCE_SAFETY_HOLDS`. L’adoption ne
l’appelle jamais automatiquement : après adoption, l’utilisateur relance son
propre preview et sa propre confirmation. Les autres holds du manager sont
inchangés et Organizer demeure read-only.

## 6. Preuves et limites

Les fixtures sont synthétiques SQLite/fichiers ; aucune bibliothèque réelle
n’est modifiée. `tests/test_core_p0_8776_historical_dedup.py` déroule une paire
sans reçu exact, avec catalogue actif, backup non concordant et journal legacy
terminal : comptage Organizer, adoption, relink du catalogue, retrait confirmé,
conservation du backup et du journal, absence de nouvel OriginLink. Un second
cas vérifie qu’un checkpoint actif bloque toujours.

Les tests `test_legacy_adoption_tool.py` et
`test_legacy_adoption_maintenance_e2e.py` du plugin Audit couvrent le filtrage
des previews, les plans forgés ou ambigus, la conservation des historiques et le
parcours réel hôte/verrou/broker sur fixtures synthétiques. Les suites existantes
couvrent séparément les profils différents, SHA/inode modifiés, symlinks,
références opaques, confirmation/verrou, courses de configuration, tombstone,
postcheck et reprise. Les résultats exacts et le SHA sont consignés dans la PR de
livraison ; une CI verte ne constitue pas une autorisation de campagne réelle.
