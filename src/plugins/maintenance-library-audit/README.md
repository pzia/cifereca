# Audits de bibliothèque (0.2.12)

Outils de maintenance disponibles : audit des couvertures, audit des langues,
contrôle d’intégrité en lecture seule, audit du nommage, réparation transactionnelle
du nommage, adoption des placements legacy, nettoyage des copies physiques
doublonnées et reprise des nettoyages interrompus.

Les outils de mutation passent par le broker Core `library.maintenance` ;
le plugin ne modifie pas directement SQLite et ne télécharge pas de livres.
La suppression de doublons ne doit jamais confondre les profils ni effacer
les références de provenance.

Depuis #8776, `maintenance.cleanup.duplicates` est activé par défaut pour le
seul pipeline canonical : preview read-only, confirmation explicite, verrou
partagé, revérification physique/références, tombstone et reprise. Les
historiques d’acquisition sont conservés sans veto autonome ; les checkpoints
actifs et références opérationnelles non résolues bloquent toujours. L’ancien
moteur `delete_duplicate` et les autres outils suspendus ne sont pas réactivés.

## Adoption legacy puis dédoublonnage séparé (#8778)

Dans **Maintenance → Organisation**, « **Adopter les placements legacy** »
utilise l’inventaire borné du profil actif puis le preview Core `legacy_adopt`.
Seules les paires exactement composées d’un Placement canonique et d’un Placement
legacy présents sur le même Artifact, avec le résultat Core
`review_required / verified_pair_source_scope`, sont proposées. Les références
actives ou inconnues et les autres preuves insuffisantes restent bloquées.

La confirmation ouvre une écriture SQLite sous le verrou partagé et revalide le
plan et chaque paire. Le commit exige `migrated`, `changed == 1` et
`removed_file is False`. Il efface seulement `placements.provider_id` et
`placements.source_item_id` du placement legacy : les deux fichiers, les
chemins, catalogues, backups, reçus, `SourceReference` et `OriginLink` sont
conservés. Les identifiants de Placement et les chemins ne sont pas affichés
dans la progression.

L’ordre utilisateur est donc :

1. revoir la paire dans **Organizer**, qui reste en lecture seule ;
2. prévisualiser puis confirmer **Adopter les placements legacy** dans
   Maintenance ;
3. relancer une prévisualisation séparée de **Nettoyer les doublons physiques**
   et confirmer seulement si le canonical dedup est encore approprié.

L’adoption ne déclenche jamais automatiquement le dédoublonnage. La paire Paris
du groupe 518 et toute campagne sur une bibliothèque réelle restent hors de ce
parcours et exigent un diagnostic séparé.

## Retrait de l’ancien outil « Réconciliation de bibliothèque »

Depuis 0.2.10, `maintenance.audit.reconciliation` n’est plus déclaré.
Le module `cifereca_library_reconciliation.py` et ses tests de présentation
sont retirés : cette commande d’audit historique n’est pas une fonction de
synchronisation convergente et entretient un deuxième parcours pour les usagers.
Les données locales, preuves SQLite, liens d’origine, placements, acquisitions
et API internes de lecture restent inchangés. Le broker optionnel
`library.reconciliation.read` est conservé temporairement en lecture seule
pour compatibilité avec les installations et consommateurs historiques.

Le moteur canonique de synchronisation se pilote exclusivement depuis la page
Synchronisation, avec consentement ON/OFF par source et restitution des états
par fournisseur/catalogue. Une absence de preuve de présence ne doit pas bloquer
une acquisition autorisée. La déduplication intervient après réception et
placement ; un échec de maintenance ne fait pas échouer la récupération.
