# #6672 / #8642 — réception verte et lot de traitement terrain

Réception terminale du HEAD fd8d0ae5dc5a3ac86acc7deb4256cd41159ea427 :
6/6 gates PASS (PR CI 47273425134, AST 47273425175, install 47273425102,
E2E 47273425076, ADEPT historique 47273425073, documentation 47273425218).
PR #8643 conserve ce HEAD vert ; pas de fusion, PU, release ou relance.

## Incrément Brotli, staging distinct

Le producteur HTTP Trace distingue transport_bytes avant décompression
et httpx_buffered_content déjà décodé. Les corps de la bande restent
authentifiés et inchangés. Le transport accepte un Content-Encoding br
unique uniquement si la représentation est attestée. Les accès directs
read_recorded/handle_request restent fermés pour ces entrées ; seul le
worker existant reçoit le corps. Un corps buffered-br ne subit aucun
second décodage. Pour transport_bytes, le worker charge libbrotlidec
système avant confinement, puis décode après seccomp avec un tampon
fixe, limite 4 Mio cumulés de sortie (et 4 Mio de bande encodée), limites
CPU/mémoire existantes, succès terminal et consommation intégrale du
flux exigés. Pas de fallback, pas de nouveau moteur, pas de dépendance
Python ni réseau. Si bibliothèque absente, résultat unknown. Empilement
d'encodages, suffixes, flux tronqué et excès restent refusés. Pas de
modification du ZIP, de ses hashes, des consentements ni du scope.
Qualification installée Linux/libbrotlidec et captures réelles à recevoir.

## Compte primaire — contrat à stabiliser avant écriture

Le compte live Paris a unique_id="" et is_primary=True. Le snapshot
autorise un alias descriptor-attesté, mais le coffre et PassiveHealth
imposent aujourd'hui 4 champs non vides pour un scope privé. La projection
registered_health et diagnostic_health_selection_current écartent aussi
ce compte. Ne pas substituer "primary" à un identifiant réel : collision
possible avec un compte littéral et confusion d'autorité. Solution
candidate : représenter le compte vide comme valeur exacte et non
wildcard seulement si provider/instance/identity complets ET compte
primaire unique, exact, descriptor-attesté et toujours autorisé ;
conserver le scope manuel tout-vide distinct. Revoir ensemble projection,
inventaire, broker coffre, sélection UI et résolution du worker ; prouver
compte secondaire littéral primary, compte absent, doublon, révocation,
A/B/ABA, stockage et restauration. Pas de modification dans ce lot.

## Délimitation des échanges d'enrichissement

Les deux ListLoans sont effectués avant _enrich_digital_loan_metadata.
Le POST SearchService EBOOKS est descriptif mais la bande actuelle reste
liée au task_ref de l'opération entière ; filtrer après capture ne
prouverait pas une bande complète. Solution candidate : sous-portée
d'observation de lecture explicitement ouverte avant les deux GET,
refermée après le dernier, référence distincte reliée à la tâche et au
snapshot typé par le Core ; maintenir task_ref pour la corrélation
historique. Aucun POST à rejouer, aucun filtrage rétrospectif, aucun
échange omis ne doit devenir invisible ; archives historiques inchangées.
Prouver liaison unique, zéro omission, fermeture sur erreur/cancel,
révocation et absence de modification du nombre ou ordre des GET.
Pas de modification dans ce lot : contrat transversal à qualifier.

NO-GO API App générique inchangé. Pas de capture terrain accessible ici.
La réception finale P-1 et main reste suspendue.
