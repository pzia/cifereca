# Maintenance : matrice de présentation (#7407)

Les groupes sont des capacités de présentation additives `maintenance.group.*`, sans autorité métier ni nouveau registre. Les contributions anciennes, ambiguës ou tierces non classées sont visibles dans une section de compatibilité. L'hôte existant conserve admission, preview, confirmation, annulation et révocation. Aucun outil suspendu n'est activé au montage.

| Contribution | Groupe principal | Contrat / ticket | Disponibilité livrée |
|---|---|---|---|
| maintenance.library.organizer | Organisation | library.organizer.read / #3176, #7087 | Revue, plan à blanc, aucune mutation |
| maintenance.audit.naming | Organisation | metadata, library.naming / #3995 | Suspendu par garde manager |
| maintenance.repair.naming | Organisation | metadata, library.naming, library.read, library.maintenance / #3185 | Suspendu par garde manager |
| maintenance.repair.legacy-adoption | Organisation | library.maintenance / #8776, #8778 | Activé sous confirmation Core, aucun fichier supprimé, dedup séparé |
| maintenance.cleanup.duplicates | Organisation | metadata, library.read, library.maintenance / #3185, #8776 | Activé sous confirmation canonique, historique non bloquant |
| maintenance.audit.integrity | Intégrité | metadata, library.read / #3185 | Suspendu par garde manager |
| maintenance.audit.covers | Qualité | catalog / #3995 | Audit read-only, version réparée admise |
| maintenance.audit.languages | Qualité | catalog / #3995 | Audit read-only, version réparée admise |
| maintenance.audit.metadata | Qualité | catalog / #7407, #6366 | Rapport agrégé partiel des divergences et compléments C ; aucune correction |
| maintenance.library.local-origin | Provenance | library.origin.read, library.origin.detail.read / #4030 | Comparaison documentaire bornée |
| Adaptateur ADEPT historique — provenances | Provenance | Core / #976 | Diagnostic local et comparaison d'inventaire ADEPT ; aucune association automatique |
| Adaptateur ADEPT historique — verrous | Reprise | Même contrôleur Core / #7244 | Diagnostic des verrous et vérification des fichiers ; aucun déverrouillage autorisé |
| Téléchargements à reprendre (adaptateur CoreUI) | Reprise | Même dialogue/file que Synchronisation / #7161, #7231 | Réarmement individuel admissible, aucun GET au clic |
| maintenance.cleanup.duplicates.recover | Reprise | library.maintenance / #3185 | Reprise supervisée des tombstones |
| maintenance.library.derived-variants | Reprise | library.derived.read / #6937 | Revue et simulation ; pas de reprise effective |
| maintenance.library.derived-capacity | Stockage | library.derived.read / #6937 | Observations séparées ; aucune restitution de quota |
| core.maintenance.cache | Stockage | cache / #3996 | Suspendu par garde manager |

Limites métier : suggestions détaillées par livre (rapport agrégé livré, aucune correction), reprise effective des variantes et autres organisations mutatrices non autorisées par cette réorganisation. Depuis #8776 et #8778, seuls l’adoption legacy et le canonical dedup sont activés, avec leurs previews et confirmations distincts ; les historiques sont conservés sans veto autonome et les checkpoints actifs restent bloquants. Recette GTK intégrée à valider. Le classement des contributions n'est pas une réception de leur moteur métier.

La matrice des contributions `maintenance.tool` est vérifiée par `tests/test_core_p0_7407_maintenance_sections.py` contre les manifestes livrés : identifiant unique, groupe, totalité des ports obligatoires, ticket et état documentés. Les trois adaptateurs natifs sont identifiés séparément ; leur unicité relève de la recette GTK réelle.

## Migration des anciens accès

- Les anciennes commandes de nommage et renormalisation restent identifiées comme suspendues dans Organisation ; le parcours guidé est l'entrée de revue. L’adoption legacy (#8778) puis le nettoyage canonique des doublons (#8776) sont deux commandes séparées, avec preview, confirmation et verrou Core propres ; les autres commandes ne sont pas réactivées.
- #8665 : Organizer n'annonce plus de renvoi générique vers Reprise. Si le bilan SQL appelle une preuve d'intégrité et que l'unique audit local read-only est effectivement monté, le renvoi contextuel déplace seulement le focus vers sa prévisualisation ; aucun plan n'est lancé. Le plugin ne connaît qu'une destination sémantique du port public ; CoreUI résout le contrôle monté. Dans la version livrée, l'audit d'intégrité reste suspendu par #3185 : le renvoi est absent et le diagnostic ciblé reste requis. L'audit, s'il est ultérieurement qualifié, ne couvre que les fichiers exposés et ne résout pas une provenance historique ni un retrait en attente. Sans preuve de la paire historique/canonique ou du tombstone exact, la revue indique le blocage. Le contrôle et la confirmation restent dans l'unique commande propriétaire.
- Synchronisation et Reprise utilisent le même dialogue de téléchargements ; les verrous ADEPT ambiguës restent non réarmables.
- Les états indisponibles distinguent garde de sécurité, port absent, contrat incompatible, configuration/dépendance absente et désactivation, sans exposer le diagnostic privé.
