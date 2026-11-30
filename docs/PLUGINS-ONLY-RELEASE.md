# Historique — parcours plugins-only retiré (#8536)

**Document conservé comme archive, non exécutable comme procédure actuelle.** Les workflows publics de preview/publication et leurs déclencheurs sont supprimés. Les commandes historiques ci-dessous ne constituent plus un parcours utilisateur. Utiliser uniquement les deux entrées [Updater](CORE-UPDATER-STATUS.md). Les preuves et fixtures internes sont conservées dans le gate PR en lecture seule.

# Releases officielles plugins-only — provenance P0

La publication d'une release plugins-only exige **une commande explicite**. Le
workflow `.github/workflows/plugins-only-release.yml` reste limité à `main` et
se lance soit manuellement (`workflow_dispatch`), soit par une modification
auditée, autorisée et fusionnée de
`.github/plugins-only-release-request.json`. Un push ordinaire ne déclenche pas
de release. La publication n'installe ni ne publie un nouveau Core.

## Dépendance obligatoire : Core réellement publié

Une release plugins-only ciblant `v<CORE_VERSION>` est **bloquée** tant
que la release Core officielle `v<CORE_VERSION>` n'existe pas et n'est
pas publiée. Avant de signer le ZIP, le workflow télécharge depuis la
GitHub Release le **wheel réellement distribué** et `SHA256SUMS`,
vérifie l'empreinte SHA-256 côté GitHub et dans le sidecar, recoupe le
SHA du commit du tag, installe ce wheel isolément et vérifie la présence
des options strictes de `cifereca-update-dev`.

Les recettes d'installation, de refus et de rollback utilisent ensuite
les **sources du tag Core publié**, et non les seules sources courantes
de `main`. Le workflow PR, qui ne publie rien, teste toujours le Core
de la branche en préparation. Une version textuellement identique ne
suffit plus à autoriser la publication.

La release Core `v0.9.44+dev.12` est publiée depuis le 09/10/2026,
mais cela ne prouve pas son installation chez l'utilisateur : le workflow
doit toujours en télécharger et vérifier le **wheel exact** avant toute
nouvelle publication plugins-only. Ne jamais réécrire une release publiée
ni son tag, notamment `v0.9.44+dev.11` et `v0.9.44+dev.12`.

## Signature et confidentialité

**Le dépôt `pzia/cifereca` est public. Les releases et leurs assets ZIP
sont accessibles publiquement ; aucune archive, fixture, capture, URL signée,
donnée XDG ou profil utilisateur réel ne doit y être déposé.** Les archives
de prévisualisation Actions suivent aussi une liste positive de chemins et
une rétention courte (voir #1143).

Le workflow officiel utilise **Cosign keyless** (Sigstore) : certificat émis
sur l'identité OIDC du workflow GitHub sur `main`, preuve de transparence
publique et bundle de signature `<tag>.zip.sigstore.json`. Ce mécanisme
reste indépendant d'une éventuelle GitHub Artifact Attestation : seul un
contrôle cryptographique des octets du ZIP, des claims OIDC et du SHA exact
constitue la preuve acceptée par l'updater. L'empreinte, l'identité du
signataire et les métadonnées Sigstore/Rekor peuvent aussi être publiques.

Le SHA-256 sidecar seul ne constitue **pas** une signature. La vérification Cosign
contrôle l'identité exacte du workflow, le dépôt, la branche `main` et le SHA de
source. La signature porte sur les **octets exacts du ZIP**.

## Contrôles obligatoires avant publication

1. Périmètre plugins-only, sélection, versions Core exacte et Plugin API.
2. Installation stricte, refus sans mutation sur Core incompatible (dont ancien
   Core réel `v0.9.44+dev.10`), conservation des états et rollback.
3. Signature du ZIP avec `cosign sign-blob --yes` et création du bundle Sigstore.
4. Vérification indépendante de la signature, du SHA et des claims workflow/ref/SHA.
5. Création de la GitHub Release **en brouillon seulement**.
6. Téléchargement des vrais assets depuis ce brouillon, re-vérification du
   SHA, de la signature et nouveau passage des gates de runtime et rollback.
7. Publication seulement si toutes ces validations aboutissent.

Si une étape échoue, **ne pas publier**. Les assets d'une release déjà publiée
ne peuvent pas être remplacés par un rerun ; utiliser un nouveau tag.

## Vérification par le destinataire

Prérequis : `gh` pouvant accéder à la release publique, `cosign` récent,
`sha256sum`, `cifereca-update-dev` disposant du mode strict.

```bash
repo=pzia/cifereca
tag="plugins-v0.9.44+dev.11-001"
expected_commit="<SHA_40_HEX_DU_RUN_OFFICIEL>"
workflow="https://github.com/$repo/.github/workflows/plugins-only-release.yml@refs/heads/main"

gh release download "$tag" --repo "$repo" \
  --pattern "$tag.zip" \
  --pattern "$tag.zip.sha256" \
  --pattern "$tag.zip.sigstore.json"

cosign verify-blob "$tag.zip" \
  --bundle "$tag.zip.sigstore.json" \
  --certificate-identity "$workflow" \
  --certificate-oidc-issuer "https://token.actions.githubusercontent.com" \
  --certificate-github-workflow-repository "$repo" \
  --certificate-github-workflow-ref "refs/heads/main" \
  --certificate-github-workflow-sha "$expected_commit"

sha256sum -c "$tag.zip.sha256"
verified_digest="$(sha256sum "$tag.zip" | awk '{print $1}')"
cifereca-update-dev "$tag.zip" \
  --require-plugins-only --expected-sha256 "$verified_digest" \
  --dry-run --json

# Après vérification du Core installé et approbation :
# cifereca-update-dev "$tag.zip" \
#   --require-plugins-only --expected-sha256 "$verified_digest" --json
```

L'updater **n'effectue pas d'appel réseau implicite** pour vérifier Cosign.
La vérification de provenance est la responsabilité du canal de distribution
et doit précéder l'installation. L'index plugins-only et les SHA internes sont
validés avant toute mutation.

## Conditions supplémentaires pour fermer P0 #787 / #839

Une CI de PR verte n'est pas une preuve de release. Il faut l'asset officiel
publié, le bundle Sigstore, les contrôles téléchargés, et les logs d'installation
compatible/incompatible/rollback avec intégrité du magasin et des données XDG.

**Attention :** la version Core `0.9.44+dev.11` a été conservée sur `main`
malgré des modifications survenues depuis le tag Core officiel du même numéro.
Une égalité de version seule ne prouve pas l'identité des octets du Core.
Tester le Core **réellement distribué** ; s'il ne dispose pas du mode strict,
la recette de fermeture globale #839 nécessite une publication Core distincte,
sur autorisation explicite. Ne pas clore P0 par déduction.

## Contrôle de bout en bout des reçus dans le gate officiel (#577)

La revue PR **et** la publication officielle utilisent
`scripts/ci-plugins-only-runtime-gate.sh` sur une installation XDG/HOME
**isolée**. Après l'installation stricte réelle, et de nouveau après
un rollback forcé, `scripts/ci_plugins_only_receipt_gate.py` vérifie
**chaque** package sélectionné : `snapshot_id`, source Git,
version Core testée, empreinte SHA-256 du ZIP complet et du ZIP plugin,
drapeau de digest contrôlé et `signature_verified: false`. Les reçus
absents, partiels, périmés, surdimensionnés, via symlink ou contenant des
champs non revus provoquent un échec **avant la signature et toute création
de brouillon de release**.

Ce contrôle prouve la **persistance et le rollback de la provenance dans
le store installé par le gate**, pas une preuve de Cosign ni une installation
sur le poste utilisateur. La signature du ZIP téléchargé est validée
indépendamment par le workflow et le même gate est rejoué sur les assets
téléchargés de la release encore en brouillon, avant publication. La
recette GUI/XDG utilisateur et la coexistence avec une future release
complète restent requises pour la clôture globale de #577.

## Reçu local de dernière mise à jour (#577)

Après **installation réelle**, validation de l'index, contrôle des packages et
smoke réussi, `cifereca-update-dev` écrit pour chaque package sélectionné
`<plugin-store>/<package-id>/.cifereca-last-plugin-update.json` **dans la
transaction sauvegardée**. Un échec de smoke, de vérification ou d'écriture
provoque le rollback du package et de son reçu. Aucun reçu n'est produit
par `--dry-run` ou pour les packages non sélectionnés.

Le reçu borne et valide les champs `scope`, `version`, `snapshot_id`,
`source_git_commit`, `core_version_tested`, SHA-256 du snapshot et du
package. Il est visible via `package_inventory.last_plugin_update` et
`diagnostic.last_plugin_update` (sans identifiant de compte ni chemin
local). Le lecteur refuse les symlinks, JSON anormal et les versions qui
ne figurent plus dans l'inventaire installé.

`trusted_digest_verified` signifie **uniquement** que les octets du ZIP
correspondaient au SHA fourni au CLI. Le reçu local ne prouve ni que la
signature **Cosign a été vérifiée**, ni que la GUI courante a rechargé le
package ; `signature_verified: false` est explicite. Le tag/identité
OIDC et le bundle Sigstore doivent toujours être vérifiés indépendamment
**avant l'installation**, comme décrit plus haut. La GUI doit être
redémarrée et inspectée dans le même HOME/XDG pour attester la version
réellement chargée. Les installations antérieures à ce mécanisme exposent
`last_plugin_update: null`, sans fausse provenance reconstituée.

Les tests CI couvrent un et plusieurs packages, statut désactivé conservé,
refus strict, dry-run, rollback et tampering du reçu. **Aucune release
automatique n'est déclenchée par cette évolution.**

## Gate Numilog spécifique : Core publié contenant les correctifs (#2095)

Le plugin Numilog peut avoir une version plus récente sur `main` alors que
le Core officiel publié `v0.9.44+dev.12` précède les correctifs requis.
La simple compatibilité de Plugin API, l'égalité des chaînes VERSION ou un
smoke depuis le checkout **ne sont pas des preuves suffisantes**.

À la publication plugins-only, une sélection contenant
`org.cifereca.provider.numilog` déclenche maintenant le contrôle
`scripts/ci_numilog_core_release_gate.py` sur le **SHA du tag du Core
officiellement publié**, lui-même associé au wheel téléchargé et vérifié par
le workflow. Le gate exige la version du manifeste Numilog >= 0.1.51
et les ancêtres de trois fusions prérequises dans ce tag :

- `#2081` : projection diagnostique Numilog sans secrets ;
- `#2117` / `#2112` : rattachement de l'ACSM acquis à l'achat exact ;
- `#2125` / `#2114` : rafraîchissement Recherche après indexation.

Si l'un des commits manque ou si la topologie Git ne peut pas être
vérifiée, le workflow s'arrête **avant toute signature, brouillon ou
publication**. Un test dans la CI de revue confirme le refus sur le tag
historique `v0.9.44+dev.12` ; les autres plugins ne dépendent pas de ce
contrôle spécialisé. Ce gate ne constitue pas une approbation de release,
ne prouve pas la version chargée par la GUI et ne dispense pas des tests
du vrai wheel, de Cosign, du rollback et de la recette XDG.

## Validation de transaction multi-packages sur installation réelle de CI (#577)

La PR `plugins-only-release.yml` maintient son test mono-package
Diagnostics, puis construit **un deuxième ZIP explicitement limité** aux
packages `org.cifereca.transport.http` et
`org.cifereca.ui.page.diagnostics`. Le test en vérifie les deux identités
dans l'index (ainsi que les checksums) **avant** d'utiliser les gates
existants avec un XDG/INSTALL_ROOT temporaire indépendant du test mono.

Ce second passage exerce la vraie commande `cifereca-update-dev
--require-plugins-only --expected-sha256` : remplacement des deux
packages, sauvegarde et conservation du statut actif/inactif, reçus
installés et identité SHA-256, refus sur un Core réellement plus ancien,
smoke volontairement échoué et rollback exact de l'arborescence. Aucun
compte ni plugin de l'utilisateur n'est utilisé. Les deux ZIP sont
des **artefacts de validation PR**, pas des releases distribuées.

Cette preuve CI multi-packages ne remplace pas la recette de montée
depuis une ancienne release complète sur une installation utilisateur,
la GUI redémarrée ni la coexistence avec une future release complète ;
#577 reste ouvert pour ces critères. Aucune publication sans demande
explicite.
