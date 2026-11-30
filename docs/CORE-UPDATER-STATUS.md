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

## ZIP officiel complet (contrat candidat #8535)

Le producteur assemble les entrées Git du commit exact et les wheels
admises par le mécanisme de quarantaine existant. Le premier profil est
Linux x86_64 / Python 3.11, correspondant au runner de release actuel ;
les autres profils ne sont pas déclarés qualifiés par ce changement.
L'artefact est ajouté à la liste stricte de publication et aux vérifications
Sigstore existantes, sans nouvelle release déclenchée par ce changement.

Après vérification indépendante de la signature officielle et du SHA256
associé aux octets signés :

```sh
cifereca-update /chemin/release.zip --expected-sha256 EMPREINTE_VERIFIEE
```

L'updater ne prétend pas effectuer lui-même la vérification Sigstore :
il vérifie l'empreinte fournie sur les octets de sa copie privée avant
extraction, exige le manifest plugins, les sources et la wheelhouse, puis
utilise `install_source` avec sauvegarde pré-activation. Le reçu distingue
`caller_supplied_digest` de la provenance GitHub. Les appels internes
historiques à `install_archive` restent possibles sans ce paramètre ;
l'interface CLI publique l'exige. La commande `--dry-run` n'exécute ni
pip ni activation. Le gate existant de full-install est routé vers le ZIP
complet et conserve la preuve de rollback Core + plugins. Ce gate ne
constitue pas encore une preuve de signature de publication réelle.
