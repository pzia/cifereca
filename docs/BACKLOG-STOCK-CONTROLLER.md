# STOCK : continuation inter-runs authentifiée

Le contrôleur `python3 -m scripts.backlog_stock_controller` utilise le
`gh` déjà authentifié en pzia (ID 11092036). Aucun PAT supplémentaire,
aucun droit Actions accordé au bot. Il ne contient aucun writer de corpus.

Sur main exact après qualification, le propriétaire publie sur le ticket
clos #8564 un commentaire **non déclencheur** préfixé par
`BACKLOG-DELEGATED-ROOT v1` (saut de ligne, puis l'enveloppe JSON
existante mode/main_sha/request). Ce commentaire ne doit pas être édité.
Chaque purge exige sa propre revue exacte, preuve canonique, manifeste
et SHA de staging ; le contrôleur ne les fabrique pas. Pour une campagne,
le request reste la politique STOCK existante et son prédécesseur.

Invocation depuis le dépôt, avec les vrais identifiants des commentaires :

```bash
python3 -m scripts.backlog_stock_controller --main "$MAIN" --stock-command "$ROOT"
python3 -m scripts.backlog_stock_controller --main "$MAIN" \
  --purge-command "$REVIEW1" --purge-command "$REVIEW2"
```

Le contrôleur peut aussi recevoir les deux types de racines dans une
invocation, si les revues de purge exactes sont déjà disponibles. Il
reçoit STOCK_DONE avant toute purge du groupe, puis traite les revues
séquentiellement. Les commentaires historiques déclencheurs ne sont pas
des racines. Aucun changement de main autorisé pendant cette invocation.

Chaque dispatch renvoie l'ID exact du run (API 2026-03-10). Le job
déjà délégué relit le commentaire, son empreinte et son auteur, applique
les mêmes gardes, limites et writer natif. Un reçu root/main exact est
exigé avant le run suivant. Si le quota GitHub réel est insuffisant mais
son reset connu, le processus attend ce reset ; quota inconnu ou erreur
transport, garde, divergence, stagnation ou reçu ambigu = arrêt.
Aucun retry automatique d'une mutation ou d'un dispatch incertain.

Limite : ce contrôleur est un processus propriétaire externe à Actions ;
il doit rester en fonctionnement sur une machine de confiance. Il ne
réactive pas le cron, n'accorde aucune nouvelle autorité, et ne crée pas
de revue automatique. En cas d'interruption, réconcilier le dernier run
identifié avant de relancer. La reprise native du curseur demeure
idempotente. Le plafond de campagne reste celui de la variable
BACKLOG_DELEGATED_AUTHORITY, modifiée uniquement par le propriétaire.


## Candidat : ordonnanceur nocturne autonome

Réception de la cohorte historique : #8564/7403581251 (8/8 purgés).
Le chemin ci-dessous est **inactif tant que le propriétaire n'a pas activé
`BACKLOG_NIGHTLY_ENABLED=true` après qualification**. Ne pas configurer le
switch pour un essai non reçu. Le propriétaire doit en outre choisir
explicitement `BACKLOG_NIGHTLY_MODE=pilot` (premier passage FLUX seul)
ou `queue` (ordonnanceur général) ; toute autre valeur ou absence refuse
le départ. Aucun PAT, droit Actions supplémentaire, dispatch récursif,
nouveau workflow ou writer de corpus.

- Le tick existant H:24 UTC est une opportunité, pas une garantie. L'horloge
  réelle du runner, convertie avec Europe/Paris (DST), autorise le départ
  entre 03:00 inclus et 05:40 exclu, afin de réserver 20 minutes à un lot.
  La cible est la première opportunité à partir de 03h locale (normalement
  03h24). Un tick retardé hors fenêtre ne mute rien.
- Le job `nightly` acquiert le même groupe `backlog-compaction`. Lorsque
  le switch est actif, les anciens jobs mutateurs directs sont exclus,
  y compris fermeture FLUX et dispatch ; le FLUX nominal rattrape par
  curseur. Les audits manuels en lecture seule restent disponibles.
  En mode `queue` uniquement, un seul job enchaîne FLUX, revues de purge
  FLUX, au plus une campagne STOCK, puis revues de purge STOCK. Au plus trois lots délégués par tick
  et 12 min de départs ; la limite native de 300 requêtes par lot (360
  pour FLUX V2), les réserves, le quota réel et les gardes restent intacts.
  La mesure en log est le nombre de requêtes REST du port, distinct des
  opérations Git et du quota partagé. Aucun délai imposé au milieu d'un
  writer natif ; une interruption laisse un état réconciliable.
- Les plans nocturnes sont des commentaires propriétaires immuables sur
  #8564 clos, association OWNER et login/ID exacts. L'événement schedule
  reste authentique : aucune fabrication de `workflow_dispatch` ni
  d'identité pzia. L'autorisation permanente existante (modes, limites,
  switches) est revérifiée pour chaque commande. Un plan ne modifie pas
  l'autorité. Le code est épinglé à main, et main est revérifié.
- Un nouveau commentaire de plan contient deux lignes, le préfixe
  `BACKLOG-NIGHTLY-PLAN v1` puis un JSON exact. Forme (exemple non
  opérationnel, empreintes fictives) :

```json
{"main_sha":"<main exact>","predecessor":null,"commands":[{"mode":"stock-cycle","main_sha":"<main exact>","request":{"cutoff":"2026-12-01T00:00:00Z","category":"diffuse","predecessor":"<campagne terminale>","approvals":[{"number":123,"manifest_sha256":"<empreinte native>","public_and_inactive":true}]}}]}
```

  Pour un plan ultérieur, `predecessor` du plan = SHA Git exact de
  `staging/backlog/nightly-cursor-v1` (distinct du prédécesseur STOCK).
  Les commandes réutilisent les enveloppes des racines existantes, dans
  l'ordre flow-purge, stock-cycle, stock-purge ; max 20 purges distinctes
  et une campagne STOCK sous limites permanentes. Ne pas préparer une
  purge avant son DONE/staging/revue exacte. Une campagne et sa purge
  peuvent être deux plans successifs. Le plan le plus récent est retenu ;
  pas de retour à un plan ancien, pas de balayage des anciennes racines
  de dispatch. Les agents habilités peuvent publier ce plan par leur
  connecteur propriétaire ; cela n'élargit pas les droits de celui-ci.
- Le curseur de file contient le numéro/empreinte du plan, son main, son
  index, la phase, le nombre d'essais et le dernier reçu borné. Chaque
  changement est sous bail exact, relu. Les journaux natifs et les deux
  curseurs FLUX/STOCK restent les preuves de corpus. Un reçu perdu après
  mutation laisse `running` : pas de rejeu automatique incertain.
  Un nouveau plan explicitement relié au curseur permet de reprendre
  après réconciliation. Aucun saut d'une file non terminée sur même main.
- Seules les dérives de pagination/observation du garde avant writer
  peuvent être différées, au plus trois tentatives espacées par les ticks.
  Le quota insuffisant reporte sans commencer de lot. Toute autre erreur,
  référence entrante réelle, stagnation ou reçu incertain arrête la file.
  Ne pas relâcher la double observation ; la sérialisation des writers
  n'empêche pas les autres agents de modifier des tickets ouverts.
- Un main avancé rend le plan inopérant. L'agent réconcilie la progression,
  les reçus et les empreintes documentaires et republie un plan exact sur
  le nouveau main, sans commande locale. Ne pas réécrire les anciennes
  revues ou purger sur main périmé. Aucun rebind automatique n'est admis.

### Pilote FLUX one-shot (après qualification et arbitrage explicite)

Le mode `pilot` n'exécute qu'une invocation native de FLUX V2 (au plus cinq
candidats, pas nécessairement une mutation). Aucun plan délégué, purge ou
STOCK ; les trois variables BACKLOG_FLOW_PURGE_ENABLED, BACKLOG_STOCK_ENABLED
et BACKLOG_STOCK_PURGE_ENABLED doivent valoir exactement false. L'autorité
FLUX nominale et tous ses gardes restent inchangés.

Le commentaire OWNER immuable sur #8564 doit avoir exactement le format
ci-dessous (exemple non opérationnel) :

```text
BACKLOG-NIGHTLY-PILOT v1
{"main_sha":"<main exact>","date":"<YYYY-MM-DD Paris>"}
```

La dernière autorisation propriétaire seule est retenue, sans repli. Tout
plan nocturne propriétaire préexistant est incompatible avec le pilote.
La date est celle du départ effectif à Paris, dans la fenêtre 03:00–05:40 ;
un SHA périmé est refusé. Un curseur nightly-cursor-v1 déjà présent interdit
tout nouveau pilote, quelle que soit sa phase ou la date demandée.

Après vérifications de provenance, de main, de quota et de sélection, le
bail CAS crée le curseur nocturne avec phase running, reason
pilot-flux-one-shot et empreinte de l'autorisation. Le reçu CLAIMED atteste
le bail relu. Les contrôles sont renouvelés après acquisition ; la date
et l'heure sont revérifiées après la dernière observation distante de la
ref et immédiatement avant l'appel natif. Un refus ou une perte de reçu
après acquisition laisse le bail consommé ; aucun second passage, même
sans mutation attestée. Un retour natif accepté produit DONE, qui atteste
la consommation, pas nécessairement une mutation de corpus. Une erreur
ou interruption conserve running ; ne pas effacer le curseur ni basculer
en queue pour contourner ce marqueur. Toute évolution ultérieure exige
une décision et une réconciliation distinctes.

Budget : 360 requêtes REST FLUX + 300 observation au plus, réserve de
quota 20, job 20 min. Les opérations Git sont distinctes. Les événements
NIGHTLY_PILOT_CLAIMED, NIGHTLY_FLOW_OBSERVATIONS, NIGHTLY_FLOW et
NIGHTLY_PILOT_DONE, les journaux natifs, les empreintes des refs et les
compteurs permettent la réception. Le passage est expiré logiquement
après la fenêtre/date ou consommation du bail ; aucun changement
automatique de variables ni reprise des writers historiques.

Après arbitrage seulement, vérifier les variables et l'absence de job
mutateur déjà admis ; sélectionner pilot, mettre les trois switches
purge/STOCK à false, puis passer BACKLOG_NIGHTLY_ENABLED à true pendant
que BACKLOG_NIGHTLY_PROBE_ENABLED est encore true. Ensuite seulement,
passer PROBE_ENABLED à false. Pour revenir à la sonde, mettre
BACKLOG_NIGHTLY_PROBE_ENABLED à true avant de mettre BACKLOG_NIGHTLY_ENABLED
à false. Ne jamais laisser les deux switches false pendant cette transition ;
un job déjà admis n'est pas révoqué rétroactivement. Ne restaurer aucun
switch de purge/STOCK automatiquement. Aucun switch n'est configuré par
le présent correctif.

### Reprise FLUX seul après réception du pilote

En mode `queue`, le propriétaire peut confirmer une fois la réconciliation
du pilote dans `BACKLOG_NIGHTLY_RECONCILED_PILOT_SHA`. La valeur est le SHA
Git exact du `nightly-cursor-v1` terminal, relevé dans `NIGHTLY_PILOT_DONE`
après rapprochement du run, de l'autorisation et des reçus FLUX natifs.
Le bail reste en place, avec `reason=pilot-flux-one-shot`. Un état `running`,
un reçu incertain ou un bail divergent reste bloquant.

Chaque tick vérifie avant le writer le bail `done` exact, le commentaire
pilote OWNER immuable, l'absence de tout plan nocturne propriétaire et les
trois switches purge/STOCK à `false` explicite. Le commentaire historique
reste lié au SHA du pilote. Le checkout du tick reste contrôlé contre le
main courant. Le tick appelle FLUX V2 une fois, dans la fenêtre Paris,
puis s'arrête après les reçus `NIGHTLY_RECONCILED_PILOT_VERIFIED` et
`NIGHTLY_FLOW`. Le mode ainsi autorisé ne traite aucun lot délégué et
ne modifie pas le bail du pilote. Les curseurs et gardes natifs de FLUX
restent applicables. Un SHA de réconciliation absent ou vide laisse le
pilote bloquer la file. Un SHA renseigné mais invalide est refusé.

Pour une mise en service distinctement autorisée, repartir de la sonde V2,
renseigner le SHA de réconciliation et `BACKLOG_NIGHTLY_MODE=queue`, puis
suivre l'ordre des deux switches nocturnes décrit ci-dessus. Les ticks
suivants réutilisent cette décision sans commentaire ni dispatch par nuit.

### Sonde réelle non mutatrice avant activation

Après fusion et réception main, publier sur #8564 un commentaire OWNER immuable
non déclenchant, avec exactement deux lignes :

```text
BACKLOG-NIGHTLY-PROBE v2
{"scope":"read-only-current-main"}
```

Le propriétaire active uniquement `BACKLOG_NIGHTLY_PROBE_ENABLED=true`,
laisse `BACKLOG_NIGHTLY_ENABLED` absent/false ; la sonde schedule a les
permissions contents/issues read et ne crée aucun port writer ou GitStage.
Les jobs mutateurs historiques sont suspendus pendant ce mode opt-in ;
les deux switches simultanément vrais ferment les deux nouveaux chemins.
Recevoir un tick dans la fenêtre Paris sur main exact, avec
`NIGHTLY_READ_ONLY_PROBE`, ID/empreinte du commentaire, date locale, quota
REST, flags authorization_verified=false et destruction_enabled=false.
Le commentaire de sonde n'est jamais un plan ni une admission STOCK.
Vérifier tous les jobs mutateurs ignorés, refs/curseurs inchangés.
Un tick hors fenêtre ne consulte aucun port distant. Le format V2 autorise
uniquement une observation sur le main effectivement exécuté : un nouveau
commit entre deux ticks ne nécessite pas de renouveler le commentaire. Le
SHA du checkout reste confronté au main distant avant et après observation ;
une dérive pendant le tick entraîne un refus. Le reçu indique probe_version=2,
le SHA effectivement observé et l'empreinte du commentaire. Le format V1
historique (main_sha exact) reste strict, sans migration implicite. Le
dernier commentaire OWNER des deux versions est seul sélectionné, sans
repli si invalide ; une modification ou dérive de sélection est refusée.
Les plans et demandes mutatrices conservent leurs liaisons SHA exactes.
Conserver le switch de sonde jusqu'à l'arbitrage writer, puis respecter
l'ordre de bascule ci-dessus. Aucun switch n'est configuré par cette PR.

### Réception nécessaire avant exploitation

CI synthétique : DST et heures creuses, contexte et provenance, limites
et liaison des commandes, ordre, bail/cursor, perte de reçu, progression
et déféré borné. Ensuite, réception réelle du tick et du canal plan
propriétaire, puis pilote nominatif explicitement autorisé et observation
des états durables. Garder les anciennes commandes comme repli propriétaire
seulement après désactivation du nouveau switch. Une file bloquée exige une
revue, pas un retry automatique. La supervision horaire reste distincte
et en lecture seule ; pas de nouvelle admission STOCK dans cette PR.
