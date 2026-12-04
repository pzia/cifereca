# #6672 / #8642 — réception CI et limites de qualification (04/12/2026)

## Réception exacte

PR #8643, HEAD 1fcb069a730595747c7bc826698e4aea8fb15b75 : cinq gates PASS
(AST 47271870048, installation 47271870043, ADEPT historique 47271870028,
autorité documentaire 47271870101, E2E 47271870102).
PR CI 47271870049 FAIL, job 144836141211, étape Run Core tests :
30 424 pass, 49 skipped, 1 failed, 2 warnings. Unique assertion rapportée :
tests/test_core_p1_3913_diagnostic_tool_inventory.py:273,
unclassified_scripts_entrypoint:pnb_apiapp_offline_probe.py.
Correction strictement documentaire : registre CORE-P1-3913, classe F,
commande opt-in, entrée locale bornée, sortie agrégée, aucune autorité.
Aucun changement Python, test ou workflow. L'étape plugin n'est pas déclarée
reçue à partir du résultat Core. Nouvelle qualification sur le commit correctif
par la PR existante ; aucune fusion. Pas de nouveau test local de bout en bout
dans cette passe ; preuve structurelle de l'insertion documentaire seulement.

## Mesure avant/après sur arbres Git complets non tronqués

Base 6342a69560ef56e52514835cf6279b9b83897cc2, arbre
029ace1a32c0d13b87c5e150da598ad13f16c664 ; HEAD reçu, arbre
0629ec15a4709814b13a5454aca522ca67f3b32f. Modules Python racine des deux
packages, hors tests, octets Git (pas LOC ni performance).

| Périmètre | Base modules / octets | HEAD modules / octets |
| --- | ---: | ---: |
| Paris | 13 / 251097 | 19 / 257241 |
| BiblioAccess | 13 / 187154 | 17 / 190214 |
| Total | 26 / 438251 | 36 / 447455 |

La façade Paris normalize passe de 9952 à 3181 octets ; observations
BiblioAccess de 25001 à 663. Le code est redistribué et enrichi par le rejeu,
pas supprimé. +9204 octets (+2,1 %) au total sur ces deux packages.
Une garde optionnelle de livraison partagée au lieu de deux implémentations ;
une garde de complétude MyLoans commune aux chemins live/rejeu ; les deux
digests utilisent le même contrôle d'admission du snapshot typé. Aucun gain
de latence, de débit ou de LOC global ni de duplication exhaustive attesté.
Installation et AST passent sur le HEAD reçu, pas encore sur son successeur.

## DoD P-1 : réception partielle, limites terrain démontrées

- Les domaines catalogue, détail, prêts et livraison sont isolés avec façades
  historiques ; les preuves synthétiques antérieures et la matrice versionnée
  demeurent distinctes d'une capture réelle. #8540 et #7753 ne sont pas rouverts.
- #5209 atteste cinq lignes authentifiées MyLoans (2 Numilog, 3 PNB /do) en
  novembre 2026 avec corps Brotli décodé lors de l'analyse historique ; #8540
  atteste deux observations de complétude. Ces constats historiques ne sont
  pas une réception du nouveau parseur sur les octets archivés. Aucune
  archive privée accessible dans la conversation actuelle. Le transport
  de rejeu refuse explicitement content-encoding non identity : si le
  header Brotli est conservé dans la bande, elle reste unknown.
- Compte primaire Paris : le compte live créé avec unique_id vide est admis
  dans LoanInventoryScope (alias descriptor-attesté primary), mais _scope de
  provider_health_search et capture_scope_authorizer utilisent unique_id
  exact ; PassiveHealth et _validate_scope refusent un scope privé partiel.
  Le test synthétique de coordonnées primary n'établit donc pas l'admission
  du compte primaire réel de bout en bout. Ne pas remplacer l'identifiant
  vide par un alias non résolu ni contourner les gardes. Support générique
  de scope à qualifier dans une tranche distincte, sur arbitrage.
- Paris EBOOKS : _enrich_digital_loan_metadata appelle search_catalog lorsque
  le cache manque ; cifereca_paris_catalogue.py effectue POST SearchService.
  CapturedReadTransport n'admet que GET/HEAD sans corps, même pour un POST
  descriptif. La nouvelle projection d'inventaire ne résout pas la bande
  excédentaire ; refus maintenu, pas de filtrage opportuniste. Il faut une
  preuve de capture délimitée au read exact, ou un contrat générique de
  rejeu descriptif autorisé, sans élargir implicitement les droits.
- La réception individuelle #8642 ne peut pas être close : gate PR CI non
  verte, parité installée des tests plugins à recevoir, preuves terrain et
  réception main absentes. Le HOLD propriétaire interdit la fusion complexe.

## Arbitrage API App

GO pour expertise, prototype hors réseau et primitives éprouvées ; NO-GO
pour activation ou développement d'un provider générique actif à ce stade.
L'ABF décrit l'interface lecteur et le SLF distingue l'accès professionnel
sous contrat ; le groupe PNB Bpi (23/06/2026) distingue API/OPDS.
Toulouse MaBM constitue un deuxième candidat documenté publiquement
(https://www.fluxnumerique.fr/?p=216, 07/02/2022, actualisé 17/06/2022),
avec portail Syracuse et synchronisation API App indiquée. Cela n'établit
pas un deuxième établissement qualifié par Cifereca : contrat applicatif,
authentification, complétude, pagination, erreurs, formats et distribution
restent non attestés pour ce client. #2056 documente la divergence CAS 1409
vs native_form possible 1717 ; aucun extrapolation de login ni de DRM.
Sources : https://www.abf.asso.fr/162/196/865/ABF/pnb-un-dispositif-ouvert-interprofessionnel-au-service-de-la-lecture-du-livre-numerique ;
https://guide.syndicat-librairie.fr/marches-publics/le-pret-numerique-en-bibliotheque ;
https://cooperation-ressources-numeriques.bpi.fr/groupe-utilisateurs-pnb-juin-2026/ .
Aucun appel authentifié, aucune donnée privée, aucun code externe incorporé,
aucun PU/release/merge. #6672 et #8642 restent ouverts ; #8506 demeure P2.
