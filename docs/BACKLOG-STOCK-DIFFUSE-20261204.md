# STOCK diffus — réceptions historiques du 4 décembre 2026

Capitalisation mutualisée avant compactage/purge, sans nouvelle qualification métier.
Base de lecture : `6342a69560ef56e52514835cf6279b9b83897cc2`.
Les réceptions ci-dessous sont historiques, non des résultats de nouveaux tests.
Dossier des manifestes candidats : #8564, commentaire 7345133930. Le writer doit
revalider les manifestes, la portée publique/inactive et les références entrantes.
Ce document ne constitue pas une autorisation de purge.

## #7100 — hôte Maintenance

Contrat : route tools optionnelle, hôte générique sans décision métier, contributions
maintenance.tool et façade publique, Core seul propriétaire des gardes, verrou,
preview/confirmation/annulation/progression, journal et exécution. Retrait de l'hôte
sans réactivation native ; 0/1/N outils, scopes et lifecycle. Adaptateur ADEPT natif
transitoire #6777, extractions métier distinctes (#7087/#7092/#7093/#7244).
Réception [7058986105](https://github.com/pzia/cifereca/issues/7100#issuecomment-7058986105) :
#7146/#7153/#7165/#7182/#7187/#7217, #7224 HEAD d3179f6f4ecf556564c3709b9161c83a5949ffce,
merge 1bd4db9e5816366d64706eba04af2015e7a052a8, CI 44871376764,
E2E 44871376740, job 136746441470, 54/54, six géométries 920–1728,
trois outils isolés 1366 ; 27 packages/49 contributions à l'installation
historique. Témoin XTEST du cycle générique, cinq actions par signaux GTK
(et non toutes XTEST), pagination cinq PDF sans mutation. #7221 sans fusion
car quatre blobs déjà présents. Aucun dégel ni release.

## #3684 — composants partagés

Liste/détail communs pilotés par objets, DocumentRef exact et capacités déclarées
en amont, révalidation au clic ; le widget appelle la façade de cache, sans GET
fournisseur ni décision métier au rendu. Six vues : Recherche, Bibliothèque,
Emprunts, Historique, Récents, Recommandations. Récents conserve récupération,
date, provenance, chemin et actions ; profil de consultation distinct de l'autorité
de mutation. Contrats/actions/champs/cache suivis séparément (#3685/#3688/#6168/#3104).
Réception [7076540945](https://github.com/pzia/cifereca/issues/3684#issuecomment-7076540945) :
#7549 HEAD 8b83a7edda764435df177ea87e2f1b8d8eb62e99,
squash bc426c023087557955791d8206dacec1019b6ade, CI 45001978314,
AST 45001978376, GTK 45001978304 job 137145317852 : 54/54,
book-detail-960 PASS, six vues cold/offline réellement narrow, retour liste,
même sélection et focus restaurés. Régression Recommandations corrigée
par budget nul de barre d'actions vide, sans seuil abaissé. Réceptions
1024/1366/1600 antérieures. #4980/#774 gardent la recette transverse étendue
et les preuves réseau/terrain ; pas d'extrapolation.

## #7244 — reprise des verrous ADEPT historiques

Option A propriétaire du 25/11 : attestation manuelle corrélée au refus avant
lancement, même prêt/compte/profil, verrou exact et journal d'incident ;
ni génération runtime attestée ni preuve d'absence d'ABA. Copie/reçu final
prioritaires, état courant, consentement, droit actif, activation et offre
fraîche exigés. Ambiguïté = refus. Confirmation explicite, CAS exact sous
verrou de synchronisation et audit atomique ; seule la Sync canonique
suivante livre si encore admissible. Aucun nouvel emprunt ou pipeline.
Réception [7171813249](https://github.com/pzia/cifereca/issues/7244#issuecomment-7171813249) :
#8113 HEAD 9736491b102d94fd06fff8588426e0c23cb97a56,
squash 68b4b1a408b08f6d6ef9be54ec71f63c2f0ecb2f, six blobs identiques ;
CI 45675156508 (28731 passés, 29 skipped), E2E 45675156618
job 139426383832 maintenance-tools-1366 PASS, ADEPT 45675156490,
AST 45675156536, install 45675156516. 3/3 critères reçus, SQLite isolée,
BnF MockTransport, annulation, contention, rollback, révocation, audit et
Sync unique. SHA du journal ne prouve pas son contenu. Aucun téléchargement
terrain nouveau, aucune mutation réelle de recette, aucun dégel/release.

## #3228 — acquisition automatique BnF

Consentement persistant révocable par portée exacte ; capacité de livraison
positive, présence locale attestée avant GET, SHA/OriginLink/Placement atomiques,
aucun nouvel emprunt ni permission déduite d'un titre, d'un SHA étranger ou
d'une licence inconnue. Même ouvrage préexistant confirmé le 27/10,
mais pas identité binaire ou de licence démontrée.
Réception terrain [6569939728](https://github.com/pzia/cifereca/issues/3228#issuecomment-6569939728)
et clôture [6569986002](https://github.com/pzia/cifereca/issues/3228#issuecomment-6569986002) :
02/11, 4 prêts distants, 3 présents attestés et 1 acquis (loan_token GET,
ADEPT, receipt/promotion/publication ok) ; second passage 4 présents attestés,
0 pending/blocked/failed/downloaded. Consentement activé. Journal privé non
republié ; pas de preuve de lecture EPUB externe, ni de tous les cas multi-profils
ou interruption. Inventaire partiel distinct de la réception fichier (#4142/#3416).
Reliquat moteur legacy transféré à #3171 à la clôture ; extinction ultérieure
documentée dans CORE-P0-5055-BNF-CANONICAL-CUTOVER.md, sans réinterpréter la
recette initiale. Voir aussi CORE-P0-3228-LOCAL-CANDIDATE-PREFLIGHT.md et
CORE-P0-3228-BNF-LEGACY-LOG-REDACTION.md (journal privé expurgé des IDs de portée).

## #2975 — absence de prêt

Absence admise seulement sur lecture actuelle exhaustive et autorisée de la
population pertinente du compte/branche exacts, pagination terminée, session
et epoch revalidés. Scope identité/provider/credential/compte ; DILICOM et
SYRACUSE indépendants. Partiel, erreur, annulation, inconnu, compte étranger
ou HTTP 200/vide seuls ne prouvent rien. Transition realized historique
idempotente, sans suppression fichier, Artifact, Placement, OriginLink,
Notice ou ledger, sans retour fournisseur. Expiration prouvée distincte.
Réception [6418848933](https://github.com/pzia/cifereca/issues/2975#issuecomment-6418848933) :
#3321 HEAD 2e5642e, squash 1df6ccb ; CI Core, E2E GTK et install/rollback
SUCCESS, SQLite/providers synthétiques, Sync source et ouverture, absence
prouvée, présent, scopes voisins, Paris principal, partiel/contradiction,
rejeu. À la clôture, Paris/BnF unknown/partial : aucune réalisation par
absence en production démontrée. Conformance réelle suivie #3222/#3122/#3252.
Contrat historique CORE-P1-3119-LOAN-INVENTORY-CONTRACT.md ; règle normative
ultérieure ARCHITECTURE.md §1.1, pas d'inférence de recette terrain.

## #773 — simulations techniques

Matrice canonique : simulation/PLUGIN_COVERAGE.md et simulation/plugin_coverage.toml.
Réception [7032168422](https://github.com/pzia/cifereca/issues/773#issuecomment-7032168422) :
corpus V5/V6 déterministe, 16 noms/SHA, fichiers valides/corrompus,
marqueur DRM fictif, image incompressible (#6971/#6995).
A/B/C #6974 (44662230273) : 1 Artifact, 3 Placements, 8 OriginLink,
deux achats distincts, replay et suppression B/C sans emprunt de présence A ;
conversion derived sur SHA différent #6983. Maintenance #6980 (44663223701)
et #7014 (44685673617) : FS/SQLite isolés, vrai broker/index, scopes, audit
sans mutation. EPUB/PDF #6982/#6983 (44679269945), #7010 (44685042527) :
quatre profils logiciels × trois documents, originaux conservés. ADEPT
#6995 (44681814140) fictif sans secret ; transport loopback #7002/#7007
(44683753015/44684490811), 429/timeout, annulation et reprise sans GET
après reçu durable. GTK/XTEST #6991 (44681285124) vrai optimizer,
annulation, corruption, succès, borne fixture <9 s aux deux tailles ;
#7001 (44683153718), six tailles Maintenance et huit Diagnostics PASS.
Limites : pas de provisioning ADEPT réel, pas de liseuse ni PDF natif GTK,
pas d'annulation intra-stream garantie, pas de latence terrain ni simulateur
exhaustif. Runtime/Plugins/Device/Diagnostics gardent leurs propres recettes.

## Limites de la campagne

Aucune modification de code, garde, priorité ou autorité. Les six candidats
ne sont pas déclarés définitivement admissibles avant contrôle natif.
Ne pas inclure les douze refus de référence du dossier initial.
Pour chaque purge : UNIT_DONE, staging exact, preuve canonique sur main
qualifié, revue propriétaire spécifique. Le gain net inclut ce document
et les journaux/curseurs ; effacement physique non présumé.
