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

Deux parcours publics :

```sh
cifereca-update /chemin/release.zip
cifereca-update --github main
```

Le ZIP et son bundle `<archive>.sigstore.json` doivent être présents côte
à côte (ou `--signature /chemin/bundle`). Cosign est requis. L'Updater
copie les deux fichiers dans un staging privé et vérifie la signature
Sigstore de ces octets avant extraction : issuer GitHub Actions, dépôt
pzia/cifereca et identité du workflow release.yml sur main ou tag v*.
Un digest fourni par `--expected-sha256` est une épingle supplémentaire,
jamais un substitut à la signature. L'inventaire exact des packages et
le reçu de construction du wheel sont vérifiés après authentification.
La provenance signée conserve le SHA du ZIP et le commit du Core.

Les appels internes historiques à `install_archive` sans signature restent
nécessaires aux snapshots et fixtures ; ils ne sont pas accessibles via
la CLI publique. Le gate synthétique utilise un digest produit localement
et ne constitue pas une preuve d'une signature officielle réelle. Le
workflow de release conserve la vérification cryptographique effective,
avant publication. La commande `--dry-run` n'exécute ni pip ni activation.
GitHub vérifie le HEAD réellement détaché contre le SHA résolu avant
admission des dépendances ; un SHA explicite ne peut pas être remplacé par
un autre SHA retourné par l'API.

La mesure de statut sur fixture compare le coût exact de l'ancien travail
d'identité (lecture/hachage de chaque fichier et JSON des identités) à
la sortie CLI observée. La durée du premier est celle du travail
d'identité seul, non celle d'une invocation historique complète ;
la mesure ne prétend pas reproduire la machine utilisateur.
