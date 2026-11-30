# Publier une GitHub Release

Le workflow `.github/workflows/release.yml` est la source de vérité pour publier CIFERECA.

## Déclenchement

Deux modes sont supportés :

- pousser un tag `v<VERSION>` ;
- lancer manuellement le workflow **Release** avec `release_tag=v<VERSION>`.

Le contenu de `VERSION` doit être strictement identique à `project.version` dans `pyproject.toml`.

## Validation préalable

Avant toute publication, le workflow :

1. valide la cohérence du tag et des métadonnées ;
2. exécute `python -m pytest -q tests` sous Python 3.11 ;
3. valide le packaging ;
4. construit le wheel Core et le ZIP officiel complet avec sa wheelhouse admise ;
5. génère `SHA256SUMS`, signe, vérifie les assets et qualifie le ZIP signé par le vrai CLI avant publication.

Une release n'est publiée qu'après succès de ces étapes.

## Prereleases

Les versions contenant un suffixe PEP 440 de prerelease (`aN`, `bN`, `rcN`) ou un local version identifier (`+...`) sont publiées comme prereleases GitHub.

## Publication sûre et relançable

La publication crée ou met à jour d'abord une release en brouillon, charge les assets avec `--clobber`, puis enlève le statut brouillon seulement à la fin. Une relance peut donc réutiliser le même tag et remplacer les assets sans produire une seconde release.

Les seuls assets publiés sont le wheel Core de distribution, le ZIP officiel complet, leurs bundles Sigstore et `SHA256SUMS`. Le wheel ne constitue pas un troisième parcours Updater.


## Parcours utilisateur et outillage interne

Le ZIP officiel complet et GitHub main/tag/SHA convergent vers le même moteur transactionnel. Suivre [CORE-UPDATER-STATUS.md](CORE-UPDATER-STATUS.md) pour l'installation et les mises à jour.

Les workflows de preview et de publication plugins-only sont retirés (#8536), y compris leur demande active et leurs helpers de publication. Les releases et demandes historiques restent intactes dans Git et GitHub. Les snapshots internes et les tests de provenance/compatibilité/rollback mono- et multi-package demeurent qualifiés par le workflow PR en lecture seule `internal-plugin-snapshot-qualification.yml`, sans upload ni publication. Les bundles de développement ne sont plus des assets des futures releases Core. Aucun release historique n'est réécrit.
