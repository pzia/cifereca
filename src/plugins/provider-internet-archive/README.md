**Candidat en PR draft #8761.** La livraison opt-in est implémentée et prouvée avec des fixtures synthétiques et le vrai broker Core. Elle n'est pas encore qualifiée sur un fichier amont réel ni dans le parcours GTK de choix multi-formats.

## Catalogue et droits

- Advanced Search JSON, collection `internetarchivebooks`, `mediatype:texts`. Requête littérale échappée, champ structuré autorisé, anglais par défaut (désactivable ou recherche explicite de langue), 20 résultats/page, plafond 100 pages, tri identifiant, pas de préchargement. `numFound` compte des notices, pas des livres libres. Les notices mal formées ou ambiguës sont exclues avec couverture partielle ; les éditions/items distincts restent distincts.
- MDAPI sur identifiant exact à la consultation. L'inventaire descriptif conserve format amont, nom, source, taille, empreintes déclarées et restrictions. Une restriction absente n'établit ni l'accès ni un droit.
- La politique de livraison reste volontairement limitée à une déclaration CC0 explicite, sans clause contradictoire : https://creativecommons.org/publicdomain/zero/1.0/ . Elle ne certifie ni l'autorité du déclarant, ni les droits territoriaux, ni la qualité OCR/EPUB. Aucune autorité n'est déduite d'une date ancienne ou du Public Domain Mark.
- Open Library : champ `openlibrary_edition` explicite, puis clé édition exacte ET `ocaid` réciproque. Aucun rapprochement par titre ou ISBN, aucune substitution de date et aucun droit repris.

## Offres et consentement

- `acquisition_offers` réobserve MDAPI sans cache et retourne des offres EPUB/PDF distinctes, sans format préféré implicite. Chaque offre lie l'identifiant item, le nom de fichier, le format, la source, la taille, SHA1/MD5, la licence et les routes `d1`/`d2`/`dir` dans un `evidence_id` SHA-256.
- `select_acquisition_offer(item, offer_id, confirmed=True)` exigé pour toute sélection. Un identifiant inconnu, ambigu ou non confirmé ne modifie pas la notice et ne déclenche pas de GET. La sélection conserve `offer_id`, `evidence_id`, `format`, `url` et `confirmed=True` ; seuls cet état explicite rend la notice `downloadable`.
- `download_direct` exige cette sélection cohérente, puis effectue une nouvelle lecture MDAPI hors cache. Une modification de droits, de restriction, de fichier, de taille, de hash ou de `d1`/`d2`/`dir` change l'`evidence_id` et refuse l'opération. Aucun fallback vers un autre EPUB/PDF, fichier ou hôte, et aucun retry automatique.
- La révocation de `confirmed`, la suppression de la sélection ou une incohérence entre format/URL et sélection refusent le téléchargement avant l'activation du broker.

## Routes et intégrité

- Les hôtes `d1`/`d2` sont limités à des noms DNS valide de `*.archive.org`, distincts, sans port, userinfo ni IP. `dir` doit être exactement `/<numéro>/items/<identifiant>`. Si `server` est présent, il doit être identique à `d1` ou `d2`, sinon l'offre est refusée. Ce champ est projeté comme métadonnée de diagnostic mais exclu du hachage : son alternance entre ces deux alias ne change ni l'`evidence_id` ni `allowed_urls`.
- L'URL initiale est canonique : `https://archive.org/download/<identifiant>/<fichier>`. Seules les deux URLs construites avec `d1`/`d2` et `dir` sont ajoutées à `allowed_urls`. Tout autre saut est refusé avant GET.
- La source utilise `http.public_download` avec `redirect_policy="attested_https"`, `overwrite=False`, taille maximale égale à la taille attendue, SHA1 et MD5 exacts, format EPUB/PDF explicite et inspection de structure. Le Core vérifie les octets sur l'inode épinglé avant publication ; les PDF passent aussi par le lecteur borné existant. Un transport sans `transport.http.attested_https` bloque le package, sans repli legacy.
- Les erreurs, annulations, collisions, redirections étrangères, contenus malformés ou chiffrés et révocations ne doivent laisser ni fichier final, ni staging, ni artefact/placement SQLite.

## Session anonyme et preuve Core

- La session provider refuse des credentials et conserve `accounts=[]`. Les recherches publiques restent disponibles avec une credential configurée tant que la session reste anonyme.
- La matérialisation Core réutilise le précédent des providers publics : une ligne `providers.accounts` avec `anonymous=True`, sans credentials, liée à une `identity_id` réelle. Le parcours prouvé est `select_acquisition_offer(..., confirmed=True)` puis `LibraryService.obtain_search_item` ; le propriétaire et l'epoch Core sont revérifiés pendant la matérialisation.
- Le choix multi-offres dans GTK et son admission legacy ne sont pas qualifiés. Ne pas présenter les tests headless comme une recette du parcours utilisateur graphique.

## HTTP et limites

- HTTPX public, endpoints API fixes HTTPS sans redirection, JSON `identity` borné à 2 MiB, parser public, limite locale 1 requête/seconde par service dans le processus, cache session de 8 réponses/5 min, pas de retry automatique. 429/503 ralentissent la source ; une panne n'est jamais une recherche vide. Contact User-Agent requis.
- Les tests utilisent des réponses synthétiques et de vrais composants plugin/Core/transport. Le panel réel borné du 25/12/2026 a effectué quatre GET documentaires IA/OL, sans GET de livre : il ne qualifie ni redirection de stockage, ni taux de couverture, ni qualité de fichier.

**B amont et parcours UI restent NO-GO** jusqu'à une qualification explicite supplémentaire. Aucun accès restreint, DRM, contournement, crawl, compte fournisseur fictif, merge ou release n'est autorisé par ce candidat.

## Sources amont

- https://archive.org/developers/md-read.html
- https://archive.org/developers/metadata-schema/index.html
- https://archive.org/developers/simplelists.html
- https://openlibrary.org/developers/api
- https://docs.openlibrary.org/librarians/guide-to-identifiers.html
