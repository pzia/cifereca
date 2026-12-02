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
