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

## Pilote propriétaire #874 (activation séparée)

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

Après activation distincte, `issues.closed` traite le ticket admis ; la tâche
horaire et `unit-cycle` rattrapent les événements perdus et les interruptions
sur le même writer, cinq admissions par passage. Le curseur `cursor-v2`
avance sous bail Git. Le manifeste/ref est le START durable ; la comparaison
original/cible permet de reprendre sans rejouer un PATCH déjà effectif.
Cinq mutations maximum par ticket et 300 requêtes REST par exécution ; échec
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

## Capitalisation différée

Revue sommaire mutualisée par domaine ; produire uniquement une connaissance
utile. Perte historique non essentielle acceptée. Backlog réceptionne puis
autorise la purge logique, sur référence et empreintes exactes ; CI/CD exécute.
Aucune purge d'un ticket incomplet, restauré ou divergent. Dispatch propriétaire
`unit-purge` (ou `unit-restore` pour restaurer) avec `review` JSON exact :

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
journaux et documentation ; le gain avant purge est contextuel seulement.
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
