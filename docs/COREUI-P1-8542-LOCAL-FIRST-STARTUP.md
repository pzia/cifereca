# #8542 — Première projection locale au démarrage

## Contrat reçu techniquement

Bibliothèque et Récents présentent la projection physique locale autorisée
indépendamment de la fin des connexions et de l'ouverture Sync. Notification
après révocation des sessions et avant I/O fournisseur, moteur canonique
réutilisé, lectures TaskRunner, invalidations postcommit coalescées.
La fraîcheur descriptive est distincte du droit et de la disponibilité de
l'action. En partial/failed, conserver la projection locale prudente ;
aucune promotion de droits anciens, aucun nouveau moteur, aucune seconde
Sync. Préserver scope/epoch, révocation, isolation, consentement, verrou
writer et gardes acquisition/publication. Un Placement réel peut être
ouvert par le callback local autorisé ; aucun droit réseau ne s'en déduit.

## Réception et provenance

- [#8542](https://github.com/pzia/cifereca/issues/8542), génération
  `2026-12-01T14:19:15Z`, clôture technique completed ; [arbitrage](https://github.com/pzia/cifereca/issues/8542#issuecomment-7308963597).
- [#8589](https://github.com/pzia/cifereca/pull/8589), HEAD PR
  `f22b966fc7b6f858b952f78fa080a37199780aff`, squash main
  `f9f5694ef0968635421fbdb653cd3a75e1ebf8a4`.
- [Reçu final](https://github.com/pzia/cifereca/issues/8542#issuecomment-7314057931) :
  7/7 push SUCCESS, [Core](https://github.com/pzia/cifereca/actions/runs/46652231045)
  29580 passed, 42 skipped, 2 warnings ;
  [Plugins](https://github.com/pzia/cifereca/actions/runs/46652231222),
  [wheel](https://github.com/pzia/cifereca/actions/runs/46652231538),
  [install/rollback](https://github.com/pzia/cifereca/actions/runs/46652231413),
  [AST](https://github.com/pzia/cifereca/actions/runs/46652231344),
  [documentation](https://github.com/pzia/cifereca/actions/runs/46652231293),
  [E2E](https://github.com/pzia/cifereca/actions/runs/46652231292).
  E2E : premier échec APT avant tests, retry ciblé reçu, trois shards GTK,
  matrice synthétique et agrégateur verts. Callback Ouvrir testé avec
  Placement réel et Gio simulé. Ces résultats sont le reçu historique,
  non une nouvelle exécution ni une recette de production.

## Reliquats actifs à conserver

- [#8481](https://github.com/pzia/cifereca/issues/8481) : recette terrain
  avant/après froid/chaud, référence terrain `2f9d8f8bf213`. Fenêtre
  T+3,16/2,17 s, Bibliothèque T+106,08/98,68 s, connexion + sync
  89,68/82,29 s avant correction. Mesurer première peinture, disponibilité
  d'actions, fraîcheur finale, nombre de sync/rebinds, CPU/RSS sur protocole
  comparable. Captures froid/chaud reçues, opening-sync partial aux deux
  démarrages ; aucune amélioration chiffrée terrain ni PASS global présumé.
  [Froid](https://github.com/pzia/cifereca/issues/8481#issuecomment-7275743311),
  [chaud](https://github.com/pzia/cifereca/issues/8481#issuecomment-7275785386).
- [#2433](https://github.com/pzia/cifereca/issues/2433) :
  contention résiduelle du verrou d'acquisition, lectures indépendantes
  seulement sur preuve de sûreté, mutations exclusives S2/S3 et réadmission
  canonique maintenues. [Protocole MyLoans](https://github.com/pzia/cifereca/issues/2433#issuecomment-7311962769) ;
  [#8592](https://github.com/pzia/cifereca/pull/8592) tranche BiblioAccess
  distincte, non reçue par la clôture #8542.
- [#8543](https://github.com/pzia/cifereca/issues/8543) : seules les
  réconciliations ADEPT dont la redondance est démontrée ; non couvertes
  par la clôture #8542. #2431 gouvernance des pools indépendante.

Cette capitalisation ne rouvre aucun ticket, ne transforme aucun résultat
synthétique en preuve terrain, ne modifie aucun contrat de droit ou writer.
Les commentaires historiques détaillés restent en place avant admission
FLUX exacte ; aucune purge autorisée par ce document.
