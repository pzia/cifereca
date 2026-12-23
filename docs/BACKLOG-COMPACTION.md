# Assainissement informationnel — #8564 (successeur de #8195)

Un ticket clos est évalué indépendamment de sa priorité et de son motif. Un
seul exécuteur, un workflow, aucune issue de contrôle ni moteur LLM. Le gain
informationnel prime sur l'exhaustivité historique. Les connaissances
opérationnelles, décisions applicables, invariants et preuves indispensables
restent protégés. Voir la [politique de livraison](AGENT-DELIVERY-POLICY.md#consolidation-des-tickets-clos).

## Qualification et limites

État livré par cette refonte : writer et rattrapage unitaires **sous garde**.
`UNIT_WRITES_ENABLED = False` et variable `BACKLOG_UNIT_ENABLED` non activée
par cette PR. Qualification synthétique, réception CI et autorisation
mutatrice distincte avant pilote réel. La politique de pilotage est une liste
bornée (100 maximum) de snapshots exacts, attestés publics, quiescents et sans
dépendance active par Backlog, sous délégation pzia. Elle ne constitue pas
encore une autorisation permanente de toute l'histoire. Une heuristique de
secrets n'est pas une garantie de confidentialité.

- `audit --issues=N[,N,N]` : métriques et empreintes en lecture seule.
- `unit-preview --issues=N` : manifeste et gain prévisionnels.
- `unit-scan --issues=PAGE` : au plus cinq candidats clos, page suivante.
- Refus des PR, tickets ouverts/rouverts, PU, relations natives ambiguës,
  anciens contrôles, textes transférés, corpus actifs ou exclus. La revue
  d'admission couvre les références entrantes actives et les preuves uniques.
  Refus en cas de doute. Ne pas traiter les anciens inventaires implicitement.

## Stock historique — campagne finie, gardes fermées

Arbitrage propriétaire du 01/12/2026 : réutiliser exclusivement #8564,
accepter la perte historique non essentielle, viser au moins 30 % de
réduction nette, consolider les documents existants et résorber
ultérieurement les nouveaux stagings sous autorisation séparée.
L'adaptation technique ne vaut ni autorisation de compactage, ni de purge.

- Borne conservatrice : clôture au plus tard le 01/12/2026 à 00:00 UTC.
  Catégories par nombre de commentaires originaux : dense (>=140),
  intermédiaire (50–139), diffuse (0–49). Une catégorie ne suffit pas
  à autoriser une écriture : snapshots exacts et revue Backlog de
  publicité, quiescence, dépendances actives et preuves uniques.
- Exclusions impératives : #874, #3205, #8418 et toutes les exclusions
  héritées ; les trois stagings doivent rester présents aux empreintes
  attendues. Aucune mutation de leur contenu ou de leurs refs.
- `stock-preview --issues=N --stock-category=dense` : lecture seule ;
  `--stock-cutoff` peut uniquement réduire la borne. Retourne notamment
  l'empreinte, la génération et les métriques du candidat.
- `python3 -m scripts.backlog_stock_preview` : prévisualisation autonome
  déclenchée par push ciblé sur main (adaptateur STOCK ou workflow modifié),
  avec le cron existant en rattrapage. Main exact et switches mutateurs
  fermés. Cohorte initiale fixe #1010 puis #1012, traitée en lot adaptatif,
  sans temporisation entre candidats. Budget REST inchangé (300) ; inventaire
  des exclusions mutualisé par lot, puis réserve conservatrice de 134
  requêtes avant chaque candidat (deux snapshots de trois scans maximum,
  jusqu'à 20 pages de commentaires par scan, et deux contrôles de main).
  Si la réserve manque, reprendre au prochain passage. Reçus canoniques v1
  sur `staging/backlog/stock-preview-v1-N`, création sous bail d'absence
  après chaque candidat, sans texte source ni admission implicite. Chaque
  reçu lie génération, empreinte, métriques, SHA source et identifiant de run ;
  la comparaison avec la reconstruction INC-025 est explicite. Les reçus
  constituent le curseur : interruption sans retraitement du préfixe reçu,
  trou ou dérive bloquants, aucune nouvelle observation après réception
  complète. Le cron peut encore démarrer mais ne rescane plus les tickets.
  Aucune modification des issues ou des refs de corpus protégées. Ces reçus
  ne sont pas un staging intégral. Le parcours FLUX conserve son déclenchement
  à la clôture et son rattrapage horaire, sous gardes distinctes ; le push
  ciblé STOCK ne déclenche pas son writer. La suppression de la limite
  d'un ticket par heure ne constitue pas une admission du stock global.
- `stock-cycle` : dispatch manuel propriétaire sur main exact, garde
  `STOCK_WRITES_ENABLED = False` et variable `BACKLOG_STOCK_ENABLED`.
  La politique JSON du dispatch contient `cutoff`, `category`,
  `approvals` (format unitaire ci-dessous, 100 maximum) et éventuellement
  `predecessor` (SHA-256 de la cohorte précédente reçue, absent pour
  la première). Aucun déclenchement de ce mode par événement ou cron.
- Un seul curseur `cursor-v2` lie la politique avant la première écriture,
  puis avance après DONE, sans boucle automatique. Une nouvelle cohorte
  exige la réception terminale et l'empreinte de la précédente ; aucune
  admission en double. Limite cumulée de 10 000 numéros. Le writer
  unitaire reste unique : un ticket par dispatch, jusqu'à 25 mutations
  selon budget REST résiduel, avec réserve de relecture et DONE.
- `stock-purge` : garde indépendante `STOCK_PURGE_ENABLED = False`,
  variable `BACKLOG_STOCK_PURGE_ENABLED` et revue exacte unitaire
  décrite plus bas. Cohorte reçue, numéro admis, génération historique,
  staging exact, DONE authentifié et preuve canonique revérifiée.
  Les switches stock, purge stock, pilote et purge héritée sont
  mutuellement exclusifs dans le workflow. Aucun nouveau workflow.

Les contrôles complets après chaque PATCH servent aussi de précontrôle
du suivant ; la ref est recontrôlée avant chaque écriture. La fenêtre REST
non atomique subsiste : quiescence procédurale requise. L'économie réelle,
les cas de pagination instable et la reprise doivent être qualifiés
avant toute activation. Le flux futur reste hors périmètre.

### Réception quantitative

`python3 scripts/backlog_compaction.py stock-report < rapport.json`
agrège localement les mesures existantes, sans requête GitHub. Le JSON
contient `scope` (numéros éligibles figés), `before` et `after`
(lignes `{"number":N,"bytes":B,"staging_bytes":S}`, une par numéro dans
chaque état), `before_main`, `after_main` (commits disponibles localement)
et `cursor_bytes`. Les documents sont lus aux deux SHA exacts, dont
BACKLOG.md et TEST-ORGANIZATION.md. Les octets des tickets après doivent
inclure les journaux ; ceux des stagings incluent les manifestes résiduels.
Inclure les tickets éligibles non traités, sans sélection a posteriori.
La mesure rapporte la différence nette et le seuil de 30 % sur le
périmètre déclaré ; elle ne certifie pas les mesures importées ni
l'exhaustivité du stock global. Ne déclarer le gain global reçu qu'après
validation de la couverture et des preuves, hors stagings historiques
protégés inchangés. Aucun gain physique GitHub n'est présumé.

## Pilote propriétaire #874 (historique, reçu et suspendu)

L'autorisation du 30/11/2026 est limitée à #874, sans purge ni restauration.
Le writer général reste fermé (`UNIT_WRITES_ENABLED = False`). Le pilote
ne peut être exécuté que par dispatch propriétaire de `unit-cycle`, sous
variable `BACKLOG_UNIT_ENABLED=true` et liste d'admission exactement égale à :

```json
[{"number":874,"manifest_sha256":"105b9cf62cd829b7ace200a883494313391bd8c651e666601b533ffdb9f67496","public_and_inactive":true}]
```

Avant fusion/activation, recevoir le `unit-preview --issues=874` en lecture
seule sur main qualifié et vérifier l'empreinte exacte. Toute divergence
impose un arrêt. Aucun événement de fermeture ou horaire ne peut muter
pendant ce pilote, aucun curseur n'est écrit ; ni purge ni restore ne sont
accessibles par le CLI mutateur. Deux dispatches distincts (pas de rerun)
permettent de constater DONE puis l'idempotence ; fermer la variable après
réception et conserver le staging neuf, sans nouvelle autorisation implicite.

## Collecte et réconciliation

Manifeste canonique v2 (projection publique, identité stable, date de clôture,
métadonnées hachées, textes et identifiants) dans un commit Git orphelin,
`staging/backlog/issue-N-GENERATION` ; SHA-256 du manifeste et bail d'absence.
Relecture depuis un dépôt vide avant le premier PATCH, ref exacte avant chaque
écriture, vérification de l'état réel après. Aucun effacement de commentaire
ou issue, aucune mutation de titre, état, relation, label ou priorité. Les
textes longs sont remplacés uniquement si raccourcis, avec références
explicites conservées. Pas de contenu dans les journaux CI.

Le parcours événementiel et horaire est une capacité préparée, non activée ;
le flux futur n'est pas qualifié ni autorisé par la campagne de stock.
Le curseur `cursor-v2` avance sous bail Git. Le manifeste/ref est le START durable ; la comparaison
original/cible permet de reprendre sans rejouer un PATCH déjà effectif.
Cinq mutations maximum par passage unitaire historique (stock : budget adaptatif
ci-dessus), 300 requêtes REST par exécution ; échec
transport/quota = arrêt, pas de rejeu automatique de la requête ; réconciliation
au passage suivant. DONE authentifié seulement après vérification intégrale.
La sérialisation des workflows ne constitue pas un CAS REST : le gel
procédural reste obligatoire, une fenêtre concurrente résiduelle subsiste.
Toute divergence bloque le ticket, staging conservé. Une restauration
explicite inverse les seules cibles exactes par tranches et conserve le staging.

Pour le pilote, variable `BACKLOG_UNIT_APPROVALS` : tableau JSON d'entrées
`{"number":N,"manifest_sha256":"<sha256>","public_and_inactive":true}`.
Une preuve de prévisualisation seule ne vaut pas approbation. Pas de secret
nouveau ni de contenu historique dans les variables ou entrées de workflow.

## FLUX V1 — références textuelles actives, proposition gardée

Une admission nominative unique peut comporter une `reference_review` :
main exact, revue explicite, inventaire exhaustif et stable des sources
(numéro, ID commentaire ou null pour le corps, SHA-256 du texte), chemins
de preuves canoniques et leurs SHA-256 associés à chaque source. Le contenu
des preuves doit être suffisant après revue Backlog ; une empreinte seule ne
prouve pas la suffisance sémantique. Toute référence non recensée, modifiée,
disparue, relation native ou divergence de main/preuve entraîne un refus.
Le parcours ordinaire, V2, les exclusions héritées et la purge restent
inchangés ; aucune dérogation à la purge en présence d'une référence active.
La revue ne vaut pas autorisation opérationnelle.

Budget exceptionnel borné : 360 requêtes REST par exécution du writer FLUX
pour une seule génération V1 avec revue, accordé une fois sur un port neuf.
Les 198 requêtes de réserve du writer et le double inventaire intégral
sont conservés. Une allocation V2 distincte de 360 requêtes, fixe et unique
par port writer neuf après validation de la politique permanente, couvre
le budget nominal observé : 78 objets ouverts, 48 commentés, 98 lectures
pour deux inventaires, quatre lectures d'exclusions et une attestation
publique, soit 301 requêtes avec réserve (302 pour le rattrapage paginé),
avant deux relectures supplémentaires de main exact (303/304 au total).
Elle ne peut ni être rechargée ni se cumuler avec l'exception V1. Les autres
parcours (lecture seule, V1 ordinaire, STOCK, purge) restent à 300. Si le
plafond ne suffit plus, refus ou reprise gardée, jamais de réduction des
contrôles ni de réserve. La limite agent de 13 appels GitHub par passage
est indépendante. Cette allocation ne vaut pas activation V2 ni preuve
de capacité pour tout inventaire futur.

La politique V2 conserve le refus par défaut de toute GitHub App. Une option
explicite `owner_connector` peut nommer exclusivement l'identité observée
`{"id":1144995,"slug":"chatgpt-codex-connector"}`. Le compte propriétaire
(login et ID), l'association OWNER, la provenance REST présente et exacte,
la revue de quiescence, les labels, les références actives et toutes les
exclusions restent exigés. L'identité de l'application ne constitue jamais
une autorisation indépendante. Une politique sans cette option n'admet que
les actions directes du propriétaire. Ne pas activer sans arbitrage séparé.

Le raccordement nominal réutilise le job `flow-compact` existant, le même
groupe `backlog-compaction` et la CLI `flow-cycle` pour fermeture et H:17.
La branche nominale du job reste littéralement `false`, ainsi que les
gardes Python curseur et compactage. Le port writer V2 contrôle main avant
l'inventaire puis juste avant le writer ; la réserve de 198 reste disponible.
Les autorisations séparées FLUX/STOCK peuvent coexister sous sérialisation ;
le V1 nominatif, le pilote et le legacy sont incompatibles avec le nominal.
Aucun switch n'est ouvert par ce raccordement.

Pilote pressenti #8542 : [contrat et preuves locales](COREUI-P1-8542-LOCAL-FIRST-STARTUP.md).
Aucune admission réelle sans inventaire complet, preuve reçue et manifeste
exact de la génération.

## Capitalisation différée

Arbitrage commun STOCK/FLUX du 01/12/2026 ([#8564, décision propriétaire](https://github.com/pzia/cifereca/issues/8564#issuecomment-7303365403)) :
le compactage des textes admissibles peut suivre le staging intégral relu
et vérifié par empreinte exacte, sous admission et gardes applicables ;
la capitalisation n'est pas un préalable au compactage initial. Elle précède
la purge de la dernière copie intégrale dans le dispositif. Cette séparation
vaut aussi pour le flux futur, qui devra déléguer au même moteur ; elle ne
constitue ni mise en service du flux ni levée d'une garde mutatrice.

Revue sommaire mutualisée par domaine ; produire uniquement une connaissance
utile. Perte historique non essentielle acceptée. Backlog réceptionne puis
autorise la purge logique, sur référence et empreintes exactes ; CI/CD exécute.
Aucune purge d'un ticket incomplet, restauré ou divergent. Le dispatch stock
`stock-purge` réutilise `unit_purge` sous garde fermée ; le parcours unitaire
général et la restauration ne sont pas ouverts. Entrée `review` JSON exacte :

```json
{"action":"purge","number":123,"generation":"2026-11-30T12:00:00Z","stage_sha":"<commit>","manifest_sha256":"<sha256>","main_sha":"<main>","reviewed":true,"reason":"Aucune connaissance nouvelle utile après revue","evidence":[]}
```

Si une preuve documentaire est nécessaire, `evidence` contient
`{"path":"AGENTS.md","sha256":"<sha256>"}` par fichier canonique reçu ; sinon
le verdict motivé suffit. Le SHA main et les preuves sont revérifiés à la
purge. Journal authentifié PURGE-START avant suppression sous bail exact,
PURGED après absence de ref ; reprise de réception possible si interruption.
La suppression de ref n'est pas une garantie d'effacement physique GitHub.

Mesurer caractères, octets, tokens estimés, coût API/CI, staging résiduel,
journaux et documentation ; le gain avant purge doit compter le staging, et
ne se confond pas avec le gain contextuel.
Le reçu de purge mesure le gain textuel du ticket, pas un gain global
documentaire ni physique.

## Corpus hérités — lecture seule

Parcours v1 retiré après DONE de #3205 (31 mutations attendues, cinq tickets).
Conserver intégralement les deux refs jusqu'à autorisation spécifique ; aucune
reprise ni purge implicite :
- `staging/backlog/p0-3205`, commit `da766c3972202064e7ca9cf9c3ba6c6f76184245`,
  manifeste `5a04d6d5a322c1369f87793447b808f4039e2da4959ab80e40d5b7736b67f482`.
- `staging/backlog/p0-8418`, incomplet, commit `1523236e24d474ab50d8d37808a0d6a7458d9843`,
  manifeste `fd175c4944366101f0b0ea0c37686e659a79b838939eae1fd37c1c8badf1e568`.

Exception terminale #3205 uniquement, préparée sous garde fermée
(`LEGACY_3205_PURGE_ENABLED = False`). Les cinq numéros #3205, #8534, #8535,
#8536 et #8537 sont définitivement exclus, même après purge. #8418 reste
obligatoirement présent et exact. Le parcours `legacy-3205-purge` ne peut être
activé qu'après autorisation propriétaire distincte, sous variable dédiée
`BACKLOG_LEGACY_3205_ENABLED=true` et garde de code qualifiée ; le pilote
#874 doit alors être désactivé. Aucun événement automatique ne le déclenche.
Dispatch propriétaire sur main exact, première tentative, revue Backlog
JSON : `action=legacy-3205-purge`, `number=3205`, `stage_sha` et
`manifest_sha256` exacts ci-dessus, `main_sha` courant, `reviewed=true`,
`authorized=true`, `reason` motivé. Aucun document nouveau exigé si aucune
connaissance utile nouvelle. Vérifier les 31 cibles et cinq identités,
DONE authentifié, relations, ref et état stable ; journal START terminal
authentifié liant revue et état physique, puis suppression sous bail exact
et reçu PURGED. Une absence sans reçu terminal bloque toute admission ;
après START seul, seul le dispatch terminal explicitement autorisé peut
réconcilier la suppression ou constater la réception. Aucun autre corpus
v1 n'est admis. La fenêtre REST non atomique impose le gel procédural.
La purge logique n'est pas une preuve d'effacement physique.

#8207 abandonné ; exclure son maître #8249, tous ses membres/contrôles et
#8200. Les deux nettoyeurs protègent `staging/backlog/*`. Le
[contrat v1 historique](https://github.com/pzia/cifereca/blob/0ab5a86347f43582376d044971b8a920e999e64d/docs/BACKLOG-COMPACTION.md)
est une référence de lecture uniquement. Aucune réactivation ni dégel global.

### Réception de la délégation unifiée (#8564)

Arbitrage propriétaire du 01/12/2026 : les agents opérant sous `pzia` sont habilités à agir sous délégation permanente bornée. L'identité GitHub authentifie l'action, la politique permanente autorise le mode et le périmètre ; aucune distinction technique entre agent et propriétaire n'est revendiquée. Le point d'entrée `scripts/backlog_delegation.py` est une frontière d'admission du workflow unique, pas un deuxième writer. La variable de dépôt `BACKLOG_DELEGATED_AUTHORITY` est administrée séparément des demandes. Exemple de structure, **non activé** :

```json
{"version":1,"repository":"pzia/cifereca","principal":{"login":"pzia","id":11092036},"modes":["flow-purge","stock-cycle","stock-purge"],"stock_limits":{"max_issues":1,"categories":["diffuse"],"cutoff":"2026-12-01T00:00:00Z"}}
```

Le connecteur agent permet de créer un commentaire, pas de lancer directement un dispatch Actions. Canal retenu : commentaire **créé** sur #8564 clos, première ligne `BACKLOG-DELEGATED v1`, suivie d'un objet JSON exact `{"mode":"flow-purge","main_sha":"<main>","request":{...}}` ; `request` contient la revue exacte ou la politique STOCK bornée selon le mode. Le workflow vérifie le contexte GitHub, login/ID/sender et ref main, relit le commentaire par ID sur #8564 et refuse modification, absence ou divergence. Aucun texte historique ni secret dans la demande. Le ticket de contrôle #8564 est exclu de façon permanente par UNIT_EXCLUDED, propagé à STOCK et FLUX. Le dispatch manuel reste compatible. Un commentaire de sonde avec mode `probe` et request vide, SHA main exact, peut qualifier le canal en lecture seule, sans activer les gardes. Les événements sans préfixe et ceux d'autres tickets n'allouent pas de job de délégation. La sérialisation des mutations reste commune. Une demande interrompue ou non reçue doit être réconciliée par l'agent, pas automatiquement considérée comme DONE ; GitHub concurrency ne garantit pas une file FIFO.

Prévisualisation nominative #8542 par le même job en lecture seule (aucun
nouveau workflow ni droit d'écriture) : commentaire créé sur #8564 clos,
avec deux lignes et JSON compact ; remplacer `<main>` par le SHA exact reçu.

```text
BACKLOG-DELEGATED v1
{"mode":"unit-preview","main_sha":"<main>","request":{"number":8542}}
```

Le parseur refuse tout autre numéro, champ supplémentaire ou contexte divergent.
Le job réutilise `unit_legacy_exclusions` et `unit_preview`, puis relit le
commentaire et main avant d'émettre `UNIT_READ_ONLY_PREVIEW` avec `comment_id`,
`main_sha`, empreinte et métriques natives, `destruction_enabled=false` et
`authorization_verified=false`. Comparer l'empreinte au manifeste V1 fixé dans
`backlog_flow.py` ; une divergence interdit la suite, sans réécriture automatique
de l'approbation. Vérifier le run exact et les jobs mutateurs ignorés. Aucun
compactage, staging distant, purge ou droit d'activation ne résulte de ce reçu ;
la revue des dépendances actives et l'autorisation V1 restent distinctes.

Inventaire nominatif #8542 : même canal authentifié, même job en lecture seule,
commentaire compact sur #8564 clos :

```text
BACKLOG-DELEGATED v1
{"mode":"reference-inventory","main_sha":"<main>","request":{"number":8542}}
```

Le reçu `ACTIVE_REFERENCE_INVENTORY` contient uniquement le nombre d'objets,
de commentaires et de relations natives parcourus, les identifiants des
sources référentes et leurs SHA-256, ainsi que l'empreinte de deux inventaires
concordants. Même scanner que le garde writer, budget 300, au plus 100
références, aucune sortie de texte source, aucun port writer ou staging.
Le commentaire, le dépôt public et main sont contrôlés, puis le commentaire
et main relus. Toute dérive, pagination incomplète, relation native vers
#8542 ou épuisement du budget interdit le reçu. Les références textuelles
recensées ne valent pas dérogation : revue sémantique et preuves canoniques
hachées restent indispensables, puis le writer répète ses propres contrôles.
Aucune approbation automatique ; `authorization_verified=false`,
`destruction_enabled=false`.

Recette bornée, dans l'ordre :
1. Réception CI du HEAD exact ; gardes fermées. Vérifier les refus synthétiques de principal, contexte, mode, limites, exclusions et dérive, et les ports communs.
2. Recevoir la sonde réelle du canal agent sur main ; exclusion globale de #8564 déjà vérifiée. Faire recevoir la politique permanente FLUX (classe, labels, quiescence et exclusions) et les limites STOCK.
3. Après autorisation opérationnelle explicite et bornée, recevoir un ticket FLUX éligible : clôture ou rattrapage H:17, staging vérifié avant écriture, DONE authentifié, capitalisation utile ou verdict motivé sans connaissance nouvelle. Tester reprise après interruption, sans réécrire un ticket terminal.
4. Recevoir une revue exacte par Backlog habilité et purger logiquement via `unit_purge`. Rejouer l'autorisation exacte pour tester l'idempotence et la reprise après perte d'accusé. La reprise sur un main avancé requiert le SHA courant dans l'enveloppe de commande et la revue initiale inchangée, liée par empreinte au journal PURGE-START authentifié ; les preuves sont revérifiées sur main courant. Une revue ancienne sans START exact est refusée. Le FLUX reconnaît les états FLOW_PURGE_PENDING et FLOW_PURGED sans recréer de staging. Les autorisations permanentes FLUX/STOCK peuvent coexister sous le groupe de sérialisation commun ; pilote et legacy restent incompatibles.
5. Qualifier ensuite une campagne STOCK finie déclenchée par l'agent habilité, reprendre jusqu'à STOCK_DONE, recevoir les purges autorisées et mesurer le gain net sur périmètre figé (issues, stagings, journaux, documents, curseurs), coûts et absence de perte indispensable. Ne déclarer RUN qu'après réception des preuves et de l'objectif applicable.

Aucune activation, purge ou réouverture de #8564 par cette recette. #874, #3205, #8418 et Focus concurrents restent protégés.

## Passage nominal V2 / STOCK après réception V1

Pilote #8542 reçu : [PARTIAL](https://github.com/pzia/cifereca/actions/runs/46791200814),
[DONE](https://github.com/pzia/cifereca/actions/runs/46792075429),
[replay](https://github.com/pzia/cifereca/actions/runs/46792677715).
Même manifeste et staging bab34218288cdab43567dae694c62410195d1278 ;
7/7 mutations cumulées, 0 restante, 9688 → 961 octets, staging 11667 octets.
Gain contextuel seulement ; aucun gain net ni purge reçus.
Fermer le switch V1 avant la mise en service. Le writer nominal exige une
politique version 2 ; P1, P2, P3 sont des labels configurables, PU reste
interdit. La quiescence proposée de 24 h doit être reçue avant configuration.
Les variables de dépôt restent indispensables. Le job curseur seul reste
fermé pour ne pas avancer sans writer. Le canal délégué raccorde
stock-cycle, flow-purge et stock-purge ; l'admission de purge reste soumise
à l'autorité permanente et à son switch dédié. La cohorte #1010/#1012 reste liée
aux manifestes de preview reçus. Le garde commun des références actives
s'applique avant création du curseur et avant le writer ; refus sur dérive,
budget insuffisant ou référence active. STOCK conserve 300 requêtes REST,
V2 360. Sérialisation commune et protections #874/#3205/#8418 inchangées.


## Activation bornée des purges — 02/12/2026

[Arbitrage propriétaire](https://github.com/pzia/cifereca/issues/8564#issuecomment-7337490108) :
les modes unitaires flow-purge et stock-purge sont autorisés sous revue
exacte Backlog, après qualification CI et réception main. Les gardes
DELEGATED_PURGES_ENABLED et STOCK_PURGE_ENABLED sont ouvertes par cette
évolution ; elles ne suffisent pas à autoriser une demande. L'autorité
de dépôt doit contenir le mode correspondant et le switch dédié doit
être actif. UNIT_WRITES_ENABLED et LEGACY_3205_PURGE_ENABLED restent fermées.
La première recette STOCK est exclusivement #1010 puis #1012, cohorte
terminale reçue, catégorie diffuse, maximum 2, cutoff 2026-12-01T00:00:00Z.
Aucune nouvelle cohorte avant réception de cette recette et mesure nette.
La revue exacte, DONE, contrôles des références actives, empreintes,
génération, main et preuves restent indispensables. Aucune purge par âge.
Les exclusions historiques restent inchangées. Le cron nominal est H:24 UTC
depuis #8616. L'autorisation ne vaut pas réception d'une exécution.


### #8748 — calendrier nocturne redondant (activation distincte)

**Livraison fermée :** `backlog_nightly_admission.ACTIVATION_ALLOWED = False`.
La variable `BACKLOG_NIGHTLY_REDUNDANT_ENABLED=true` ne peut pas ouvrir ce
verrou. Le workflow reste strictement identique à sa version historique :
aucun nouveau cron, aucune modification du déclencheur preview sur push,
aucun nouveau passage productif. H:24 UTC, la sonde, le pilote one-shot et
les autres modes restent inchangés. La fusion de cette tranche ne modifie
pas le fichier workflow, donc ne déclenche pas son preview de changement.
Si un reçu d'admission existe malgré le verrou fermé, refuser plutôt que
le contourner, l'écraser ou rétablir un chemin non comptabilisé.

**Candidat d'activation, non déployé :** six ticks supplémentaires 03:07,
03:47, 04:07, 04:47, 05:07, 05:27 Europe/Paris. Le diff workflow candidat
est conservé au commit `01302e9afaa3877683ed824c063df0a4c5b11df9` (#8760).
Une PR distincte, sur mandat propriétaire, devra réintroduire et recevoir
le calendrier (expressions `7,47 3,4 * * *` et `7,27 5 * * *`, timezone
Europe/Paris), la restriction des autres jobs à H:24 et la sélection du
host FLUX réconcilié avec switches destructifs explicitement faux et switch
dédié true, puis ouvrir le verrou statique sous garde. Aucun changement de
variable seul ne suffit. Avant cette future fusion, vérifier que le push
du workflow ne peut pas lancer un preview non autorisé. Syntaxe native :
https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#onschedule.
Le wall-clock Paris réel reste seul juge de la fenêtre [03:00,05:40).
Neuf ticks nominaux ne constituent pas neuf admissions ni une garantie de livraison.

Après activation autorisée, le host réconcilié utilise le port GitStage existant et un reçu technique
borné `staging/backlog/nightly-flux-admission-v1`, lié au SHA du pilote reçu.
Il ne remplace ni `nightly-cursor-v1` ni `flow-cursor-v1`. Le premier tick
autorisé initialise/se ferme pour toute sa date Paris, afin de ne pas cumuler
d'éventuels passages historiques déjà exécutés avant activation. Dès une date
ultérieure, maximum trois claims par nuit civile, tous ticks confondus ;
le run_id est unique dans cette nuit, run_attempt=1 demeure obligatoire.
CAS exact, lecture distante et nouvelle vérification du main, du pilote,
du budget API et de la fenêtre avant le writer natif. Slot consommé même si
ack perdu, budget natif différé ou fenêtre écoulée après claim. Date régressée,
receipt invalide ou drift : refus, aucun rejeu automatique. Aucune modification
du quota natif par lot. Une fois armé, le plafond reste appliqué à H:24 même
si la variable de redondance est remise à false. La fermeture statique
ultérieure avec reçu existant refuse tout passage réconcilié, sans supprimer
ni réinitialiser le reçu pour retrouver un budget. Activation uniquement après
autorisation propriétaire distincte, réception exacte et vérification de
l'absence de writer ancien en cours ; aucun réglage automatique de variables.
Observer sept nuits après la première nuit scellée : passage utile, proposition,
budget/rate/admission deferred, refus et hors fenêtre distincts, cible >=5/7
nuits avec passage FLUX reçu. Un succès Actions seul n'est pas une preuve.
