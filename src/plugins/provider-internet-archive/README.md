# Internet Archive / Open Library — #8758, tranche C

**Candidat documentaire uniquement.** Pas de `acquisition.download`,
`direct_download`, compte, prêt, DRM, accès aux fichiers ni substitution
d'édition. La disponibilité d'un fichier n'est pas une preuve de droit.

## Contrats et limites

- Advanced Search JSON, collection internetarchivebooks, mediatype texts.
  Requête littérale échappée, champ structuré autorisé, anglais par défaut
  (désactivable ou recherche explicite de langue), 20 résultats/page,
  plafond 100 pages, tri identifiant, pas de préchargement. numFound
  compte des notices, pas des livres libres. Des notices mal formées ou
  ambiguës sont exclues avec couverture partielle ; les éditions/items
  distincts restent distincts.
- MDAPI sur identifiant exact à la consultation. Inventaire descriptif
  EPUB/PDF : format amont, nom, source, taille, empreintes déclarées,
  restriction observée. Ne jamais traiter ces empreintes comme des octets
  vérifiés ni déduire une absence de DRM d'un format. Une restriction
  absente n'établit pas l'accès. Pas de GET de fichier, aucun lien de
  livraison, aucun droit historique.
- Open Library : champ openlibrary_edition explicite, puis clé édition
  exacte ET ocaid réciproque ; sinon lien documentaire seul, pas de
  rapprochement par titre ou ISBN, aucun droit repris. Pas de substitution
  de date OL à la date IA. Les champs enrichis sont portés par la notice,
  leur rendu UI générique reste à vérifier.
- HTTPX public, endpoints fixes HTTPS sans redirection, corps JSON
  identity borné 2 MiB, parser public, limite locale 1 requête/seconde
  par service dans le processus, cache session 8 réponses/5 min, pas de
  retry automatique. 429/503 ralentissent la source. Une panne n'est
  jamais une recherche vide. Contact à configurer ; pas de compte fictif.

## Sources amont

- https://archive.org/developers/md-read.html
- https://archive.org/developers/metadata-schema/index.html
- https://archive.org/developers/simplelists.html
- https://openlibrary.org/developers/api
- https://docs.openlibrary.org/librarians/guide-to-identifiers.html

## Reliquat B — NO-GO actuel

Le broker public doit permettre une livraison HTTPS bornée sur hôtes
de stockage IA attestés et chemin item/fichier exact, sans redirections
génériques. Le transport existant propose any/same_origin, et les
empreintes/taille MDAPI ne constituent pas une vérification finale
avant publication. Aucun contournement dans le plugin. Qualifier
le port de validation et de livraison avec Core/CI/CD si nécessaire ;
relecture d'offre actuelle, droits/licence et restriction opposables,
consentement, EPUB/PDF non chiffré, intégrité, interruption et provenance.
Ce reliquat reste dans #8758, aucune clôture sur la seule tranche C.

Tests synthétiques, aucune mesure de couverture réelle IA/OL/Gutenberg,
aucune preuve de succès d'un fichier ou d'une acquisition en production.
Panel comparatif borné et parcours UI à qualifier après gates.
