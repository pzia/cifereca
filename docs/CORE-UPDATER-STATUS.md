# Updater — statut observé et audit explicite (#3205)

`cifereca-update --status` (ou `--json`) observe les pointeurs Core,
les identités de release enregistrées et les activations des packages liés à
la transaction courante. Il ne parcourt pas le contenu des versions plugins
et ne calcule aucun SHA de payload. `status_schema=2`, `mode=observed`,
`integrity.state=not_requested` : une observation n'est pas une preuve.
`transaction.package_count` compte les packages transactionnels, pas toutes
les versions historiques. `releases` et `release_retention` restent les
générations Core. `rollback_candidate_present` signifie présence du candidat,
pas validation de sa restauration.

- `--status --details` : ajoute l'inventaire des versions par package,
  limité aux répertoires directs et à l'ancien layout `versions/`, sans
  lecture ni hachage des payloads.
- `--status --verify` : appelle le moteur d'identité existant, calcule les
  SHA-256 des fichiers des packages de la transaction courante et compare
  les identités complètes au journal `after`. `integrity` expose couverture,
  nombre de fichiers hachés, packages comparés, différences, erreurs et durée.
  `match` signifie correspondance à ce journal, pas preuve de signature ni
  contrôle des octets du Core. `difference` inclut les modifications légitimes
  de l'historique (notamment rétention), et ne constitue pas à elle seule une
  preuve de corruption active. `unavailable` signale une référence absente,
  une lecture défaillante, une transaction non appliquée ou incomplète.
  L'observation est non verrouillée et n'est pas un reçu d'autorisation.
  Un audit sans correspondance complète renvoie un code non nul.
  Les identités et provenance Core restent des métadonnées observées.

Les consommateurs de `transaction.packages.*.files/sha256/versions` doivent
choisir explicitement `--verify` (ou `--details` pour les seules versions).
Le statut ne modifie aucun journal, pointeur, package, cache ni génération.
Les hashes aux points métier et la politique de rétention #5069 restent
inchangés. Le statut n'est ni une commande de réparation ni un GC.
