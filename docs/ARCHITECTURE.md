# Architecture CIFERECA — référence normative (modèle cible du 10 novembre 2026)

**Contrat directeur : [#3171](https://github.com/pzia/cifereca/issues/3171), décisions du propriétaire des 28–30/10 et du 01/11/2026.** Cette page définit **la cible**, et non un moteur déjà intégralement livré. Les opérations legacy et leurs gardes métier restent actives jusqu'à migration démontrée. Contrat indépendant des logs : [LOGGING-CONTRACT.md](LOGGING-CONTRACT.md).

## Décision normative — origine, offre de livraison et artefact (10/11/2026)

La cible **ne comporte aucun modèle métier de droit fournisseur persistant**. Le Core conserve **l'origine** exacte (provider, identité, credential, compte, branche, édition, et occurrence de prêt si applicable), les **artefacts finaux vérifiés** et leurs **placements**. Le plugin observe à l'instant utile si une **offre de livraison** est disponible pour cette origine et ce compte. Cette capacité actuelle n'est pas une permission ou un ownership historique à stocker dans le Core.

**Synchronisation canonique :** rapprocher les origines observées de `SourceReference → OriginLink → Artifact (SHA) → Placement` physiquement vérifiés. Si l'artefact exact existe, éviter un GET ; s'il manque, solliciter une nouvelle offre téléchargeable et, sous consentement valable, acquérir via l'infrastructure HTTP(S) commune et les contrats publics. Après traitement ACSM/ADEPT/LCP et validation du contenu final, publier l'origine et l'artefact, puis dédoublonner les copies compatibles sans confondre les comptes, les origines ni les placements de profils distincts. **Retélécharger si nécessaire et permis, puis dédoublonner** : aucun historique de pseudo-droits ou de récupération legacy n'est requis. Ne jamais effacer automatiquement un fichier utilisateur.

| Branche | Achat | Emprunt |
| --- | --- | --- |
| Observation | Inventaire personnel et offres de livraison actuelles | Occurrence exacte de prêt existant et offres de livraison actuelles |
| Absence distante | Ne supprime ni origine ni artefact | Conclure à la fin d'un prêt seulement si le scope exact a été lu avec une couverture suffisante ; inventaire BnF intrinsèquement partiel = aucune conclusion négative |
| Artefact manquant | Retéléchargement si le provider le permet | Retéléchargement du **prêt existant** si disponible ; aucun nouvel emprunt automatique |
| Mutation | Aucun achat par simple Sync | Nouvel emprunt uniquement par action explicite, avec claim durable et sans retry incertain ; un GET de confirmation peut déjà être mutateur |

La session fournisseur emploie le transport mutualisé `HTTPX_TRANSPORT` pour son authentification et ses requêtes métier ; le Core expose aussi un service générique de livraison HTTPS attestée. **Il ne faut ni déplacer le SSO/protocole métier dans le Core, ni dupliquer la pile réseau dans les plugins.** Les contrôles exacts identité/compte/credential, session/epoch, consentement, intégrité, atomicité et opérations non répétables restent obligatoires.

**Compatibilité :** les champs/ABI `right`, `rights`, `Entitlement`, `owned` et les tables legacy mentionnés plus bas sont des éléments **encore présents dans certaines implémentations**, non le modèle cible. Leur retrait exige un audit des appelants et une migration d'interface maîtrisée, sans créer un nouveau miroir de permissions ou de pseudo-capacités. Les preuves transactionnelles indispensables à un emprunt non répétable sont conservées.

## Frontière normative de récupération et opérations locales (27/11/2026, #2854)

La capacité de récupération du fournisseur est la frontière implicite de gestion des droits dans Cifereca. Un fichier final disponible localement et accessible au profil est admissible aux opérations de copie Liseuses (USB ou pseudo-liseuse locale), quelle que soit son origine. Aucun droit de copie fournisseur persistant, nouvelle consultation du fournisseur, preuve de licence, déclaration utilisateur de droits ou contrôle d'expiration de prêt n'est requis pour cette copie locale. Cette règle d'admission applicative n'est pas une attestation juridique et ne change pas les conditions de récupération, ni n'autorise de contournement DRM.

Le Core reste responsable des preuves techniques : placement exact dans le profil, octets et SHA, format compatible, consentement explicite à l'opération, cible identifiée et confinée, mutation atomique, observation physique et retrait exclusivement d'une copie gérée attestée. Un fichier inconnu, absent, altéré ou hors profil ne constitue pas un placement local vérifié. Les protections contre la modification des fichiers tiers et les collisions restent obligatoires. Le parcours physique et local utilise les mêmes exécuteurs, sans second moteur.

## 1. Parcours nominal : UNE synchronisation automatique A → B

La synchronisation d'un achat ou prêt numérique est un seul parcours métier :
1. **A : observer** les ressources du compte authentifié et leurs capacités de livraison, en distinguant identité, provider, credential, compte, **branche**, édition/item, achat/prêt, époque/session et couverture de lecture. Aucun droit historique n'est requis : une capacité actuelle de livraison positivement attestée suffit pour envisager une acquisition. Une capacité inconnue n’est pas une permission ; les refus explicites restent opposables. Une lecture échouée, annulée ou non réalisée n'autorise aucune conclusion négative. **Achats et prêts obéissent à des règles distinctes d'absence**, précisées ci-dessous.
2. **B : constater la présence** à travers la chaîne SourceReference → OriginLink(provider) attesté → SHA du fichier final → Placement **physiquement revalidé dans le profil cible**. Un même titre, ISBN, édition bibliographique, chemin ou SHA dans un autre profil n'identifie ni la provenance ni un droit.
3. **Acquérir si non satisfait** : sans preuve exacte et actuelle d’une copie locale adéquate, télécharger si l’offre est disponible et le consentement source ON, dans les contraintes de session, de licence ADEPT et de sécurité applicables. Le consentement persistant et révocable porte sur le profil/fournisseur/connexion/compte, jamais sur un fichier ou un droit individuel ; il est revérifié avant/après livraison et au commit. L'existence d'un livre local similaire n'impose pas de dialogue de réconciliation avant le téléchargement. Un scan incomplet ne prouve pas l'absence, **mais ne doit pas devenir un veto définitif** : une admission indépendante et ses contrôles locaux frais peuvent conduire à l'acquisition autorisée, ou à un refus explicite.
4. **Publier après traitement** : après téléchargement, ACSM/ADEPT et validation du contenu final, calculer son SHA-256, réutiliser le même Artifact global si SHA égal, puis publier de façon atomique Placement physique et OriginLink fournisseur et, lorsque attesté, ADEPT. La réponse HTTP, un ACSM ou un statut de ledger seuls ne valent pas livre acquis. La réception et son placement précèdent toute déduplication physique : ensuite seulement, vérifier les copies de même SHA **dans le même profil**, fusionner toutes leurs origines et références actives, puis retirer les copies redondantes de manière transactionnelle et réparable. Un échec de déduplication conserve les fichiers reçus et leurs origines pour une maintenance différée ; il ne fait pas échouer la réception ni retélécharger un fichier attesté. Aucun placement physique n’est partagé entre profils. Reprise après crash et deuxième Sync idempotente obligatoires.

**Arbitrage #8776 (01/01/2027) — historiques non bloquants.** Pour l’adoption legacy et le dédoublonnage canonique, un reçu absent, un ancien chemin non concordant ou une projection backup terminée non revalidable ne constitue plus, à lui seul, un veto. Ces historiques sont conservés comme contexte et ne prouvent ni chemin, ni droit, ni origine nouvelle. Les références opérationnelles actives, les checkpoints non terminaux ou inconnus, les variantes, déclarations et métadonnées opaques restent bloquants. Le contrat détaillé et la classification partagée sont dans [CORE-P0-8776-HISTORICAL-REFERENCES-DEDUP.md](CORE-P0-8776-HISTORICAL-REFERENCES-DEDUP.md).

### 1.1. Sémantique d'absence et de couverture — arbitrage du 01/11/2026

**Prêts (Paris, BnF-Prêt et futurs prêteurs).** Le site prêteur est l'autorité de sa **liste courante des prêts actifs**, pour la branche et le compte/emprunteur exacts. Une lecture authentifiée **réellement réussie et interprétée**, y compris une liste vide, avec pagination effectivement parcourue lorsque requise, permet de déclarer **terminé** un prêt précédemment actif absent de cette liste. Aucune preuve externe d'exhaustivité théorique du catalogue n'est nécessaire. Une réponse HTTP 200 seule ne suffit pas si la lecture ou l'interprétation a échoué. Lecture partielle/échouée/annulée, branche non lue, cache ancien, session/compte changé ou pagination requise inachevée : **aucune clôture par absence** sur le scope concerné. Une branche réussie ne clôt rien sur une autre branche. Un prêt ultérieurement observé de nouveau est actif, sans réacquisition injustifiée.

La fin du prêt est **une transition locale d'état métier**, jamais un retour distant : **ne supprimer ni EPUB/PDF, ni Artifact, Placement, OriginLink fournisseur, SourceReference historique, Notice ou provenance ADEPT** ; aucun unlink, retour au fournisseur, révocation de licence ni transfert de permission entre comptes ou profils.

**Achats (Kobo, Numilog et futurs vendeurs).** L'absence d'un achat dans l'inventaire personnel courant **ne supprime ni l'origine historique, ni le fichier, ni sa provenance**, même si la lecture est réussie. La concordance du catalogue personnel est **relative uniquement aux fichiers locaux présents et vérifiés de cette source exacte** :

- **L** = références amont des fichiers locaux dont la chaîne **Placement present → Artifact → OriginLink(provider, attesté) → SourceReference** est établie dans la même identité, connexion, credential et compte, avec octets et placement vérifiés ; ni dossier, ni titre, ni ISBN, ni SHA seul ne suffit.
- **R** = références exactes renvoyées positivement par le **catalogue personnel authentifié** lors de la lecture courante, pour ce même scope.
- **Concordance complète si L ⊆ R**, sous réserve que L et R aient réellement pu être établis ; L\R est un écart de concordance **non destructeur**. R\L alimente la convergence des achats sans copie locale attestée, après offre et consentement. L vide réellement vérifié signifie 0/0 locaux retrouvés, **pas** absence d'achats distants.

**Distinguer couverture, exécution et présence.** Une lecture réussie peut donner une concordance partielle si L\R est non vide. Une lecture échouée ou incomplète interdit de déclarer une concordance complète. Le statut source_sync success/partial/failed décrit l'exécution, **pas** à lui seul la livraison d'un EPUB ni la publication Artifact/Placement/OriginLink. Une réponse HTTP, un inventaire ou un succès ADEPT n'attestent pas la finalisation B. Ces arbitrages sont **normatifs pour l'implémentation** ; leur présence dans la documentation ne prouve pas la migration des comportements legacy.

**Pas de seconde boucle métier obligatoire de « réconciliation ».** [#2797](https://github.com/pzia/cifereca/issues/2797) porte preuve, diagnostics et **rattrapage exceptionnel** des incohérences, non un préalable universel à la synchronisation. Ne jamais emprunter, renouveler ni retourner automatiquement comme effet de la Sync.

## 2. Les cinq entités canoniques et le journal

| Entité | Autorité et cardinalité | Ne prouve pas |
| --- | --- | --- |
| **Notice (C)** | Métadonnées descriptives d'œuvre/édition, plusieurs notices et provenance **par valeur**. « Fiche Livre » est une vue, pas une sixième autorité. | Droit, possession, provenance de fichier, présence. |
| **SourceReference (A)** | Référence exacte : provider, credential, compte, identité, **branche**, item/édition, achat/prêt et preuve amont. Le fournisseur fait autorité sur les offres actuelles de livraison, sans permission persistante dans le Core. | Octets disponibles ni licence d'un autre compte. |
| **Artifact (B)** | **SHA-256 global des octets finaux**, taille, format, validation ; plusieurs profils, copies et origines peuvent le viser. | Un droit ni une copie accessible dans un profil particulier. |
| **Placement (B)** | Copie physique validée, profil et chemin ; deux profils gardent des Placements distincts, même pour SHA égal. | Origine fournisseur par nom de dossier ou droit transmis. |
| **OriginLink** | Relation persistante, multiple, idempotente, **source/preuve/contexte → SHA** : provider, manual, transfer, cifereca, adept, derived. Garde scope/profil/compte, identifiants attestés, preuve, timestamps et parent pour dérivation. | Autorisation de restauration, droit ou présence actuelle. |
| **Event/acquisition_ledger** | Chronique des opérations, erreurs, reprises et traces. | Autorité concurrente de présence ou de droit. |

Une SourceReference interne Cifereca issue d'un transfert est **ponctuelle par défaut** ; réplication continue seulement sur opt-in explicite. Un OriginLink ADEPT relie la preuve de licence/activation au **SHA final**, jamais à une prétendue licence partagée. Supprimer un Placement laisse intacts Artifact, SourceReference et liens historiques.

### Scénario d'acceptation A → B → C (NON encore prouvé en production)

- A achète L puis le traite avec ADEPT : un Artifact SHA S, un Placement A, deux liens provider A et adept A.
- A envoie une **copie physique indépendante** à B : Placement B, deux liens contextualisés chez B, transfer A→B et cifereca A→B. Aucun droit A n'est transmis.
- B achète indépendamment L ; après ADEPT B, SHA final identique S : **un** Artifact global et deux liens supplémentaires provider B et adept B, associés à sa propre origine d'achat.
- B envoie à C : Placement C + liens transfer B→C et cifereca B→C.
- Total attendu : **1 Artifact, 3 Placements, 8 OriginLink distincts** (2 provider, 2 adept, 2 transfer, 2 cifereca). Rejouer ces étapes ne crée pas de doubles liens.
- Après suppression locale B/C, retirer ou invalider seulement leurs Placements, jamais les huit liens ni l'origine B. B peut retélécharger si le fournisseur propose toujours une livraison ; C n'est pas restauré depuis le seul transfert ponctuel.
- Une conversion EPUB changeant le SHA donne un nouvel Artifact et un lien derived vers le parent (convertisseur, version, paramètres), sans création de pseudo-droit.

Les huit liens exigent **tests de persistance SQLite, crash-recovery et origines isolées**. Huit objets Python en mémoire ne prouvent pas cette livraison. Un même titre peut recouvrir plusieurs éditions et plusieurs SHA ; un SHA commun n'implique aucune licence ni déduplication de copie inter-profils.

## 3. Responsabilités

**Core** : sélection de sources et de comptes exacts, décision A→B générique, scopes/époques, inspection SHA et Placement, cache/verrous, consentement/admission, transactions, publication et reprise, journal de faits. Il manipule des provider_id opaques, pas la sémantique Kobo/Numilog/BnF.

Une Sync explicitement scopée conserve `(identity_id, provider_id, credential_id, account_id)` indépendamment du profil affiché, y compris pendant une lecture ou une livraison asynchrone. Sa génération Core `_source_context_epoch` est révoquée avant déconnexion/reconnexion, fermeture ou reconfiguration ; `_account_context_epoch` continue d'invalider les projections et recherches liées à la sélection UI. Les contrôles du compte/session vivant, de la liaison SQLite, du consentement et des octets restent obligatoires jusqu'au commit. Un plugin qui vérifie le propriétaire appelle `IdentityBroker.accounts(identity_id)` avec l'identité épinglée : sans argument, le broker expose seulement le profil UI courant. Tests : `test_source_sync_selection_independence.py`.

Les sous-répertoires d'un profil (`numilog/acsm-…`, `manual/`, `other/` ou autre) ne changent pas la satisfaction d'une référence exacte. Six achats déjà attestés peuvent être reconnus avec zéro GET ; trois fichiers sans origine attestée restent insuffisants pour éviter une acquisition autorisée. Après livraison, le SHA final réutilise l'Artifact existant et ajoute les origines exactes, sans supprimer de copie physique ni attribuer le fournisseur d'après le dossier. Recette synthétique à deux fournisseurs : `test_source_convergence_nested_purchases.py` ; elle ne répare ni ne certifie les six fichiers d'une base de production non fournie.

Pour qualifier un refus Numilog legacy, chercher `local_presence_check` et l'`item_id` exact dans le journal brut : scope identité/credential/compte, source et `task_ref` lorsqu'existant, garde du reçu, placement/chemin, empreintes attendue et observée quand réellement calculées. `file_unavailable` ne prouve pas l'absence physique ; `file_fingerprint_verified` constate uniquement le contrôle des octets. Seul `verified`, après relecture des preuves et du contexte, qualifie la vérification locale complète. Un reçu incomplet/étranger, plusieurs reçus, un fichier non vérifiable, un changement de preuves et une exception locale restent distingués sans nouvel accès réseau, scan ou acquisition. Les exceptions originales restent dans ce journal, l'annulation se propage ; ces traces ne créent aucun droit ni OriginLink et ne remplacent pas le moteur canonique. Tests : `test_numilog_local_proof_diagnostics.py`.

**Plugins** : inventaires/SourceReference et preuves fournisseur/branche, offres et protocoles d'acquisition, prérequis ADEPT propres, adaptations exactes via cifereca.plugin_api uniquement ; transport HTTPX Core partagé sauf exceptions explicites. Pas d'import de Storage privé ni de droit fabriqué depuis une Notice.

**Service IA optionnel** : le Core possède le transport LLM, l'admission et la configuration ; les plugins utilisent uniquement le service public optionnel et gardent leur fonctionnement sans IA. Une configuration active manuelle, aucune autorité métier dérivée d'une génération. Contrat et preuves : [LLM_OPTIONAL_SERVICE.md](LLM_OPTIONAL_SERVICE.md).

**CoreUI** : afficher séparément état inventaire/offres disponibles (A), notices (C), copie vérifiée/liaison (B) et acquisition. Le succès de lecture distante ne prétend jamais « fichier présent » ; une erreur d'acquisition ne doit pas être présentée comme une absence de droits.

Le catalogue public fournit des Notice descriptives et éventuellement un cache, **jamais une bibliothèque possédée**. Un fichier dans manual/, acsm-import/ ou other/ n'acquiert pas une origine fournisseur par son répertoire. Contrats : [PLUGIN-BOUNDARIES.md](PLUGIN-BOUNDARIES.md), [#2385](https://github.com/pzia/cifereca/issues/2385).

## 4. État réel et migration sans double autorité

**État vérifié sur `main` le 30/10/2026, après [#3738](https://github.com/pzia/cifereca/pull/3738), [#3739](https://github.com/pzia/cifereca/pull/3739) et [#3740](https://github.com/pzia/cifereca/pull/3740) (merge `f747810`).** La cible n'est plus seulement un plan en mémoire : un moteur Core et des transactions SQLite v14 sont intégrés. Cela ne constitue pas une recette fournisseur complète ni la fin de la migration legacy.

| Tranche intégrée | Point d'entrée / preuve de code | Limite |
| --- | --- | --- |
| Admission des observations exactes et persistance positive A | `core/rights_snapshot_read.py`, `core/canonical_sync_stage.py` ; tests `test_core_p0_3171_canonical_sync_stage.py` | Une lecture de prêts échouée ou partielle ne permet aucune clôture par absence ; une liste courante de prêts lue avec succès peut constater leur fin sans supprimer le fichier ni les preuves historiques. Les fournisseurs sans ABI optionnelle restent compatibles. |
| Vérification fraîche B par profil et exécution de convergence | `core/convergence_verified_presence.py`, `core/convergence_execution.py`, `core/canonical_selected_offers.py` ; tests SQLite de deux faux fournisseurs | Ni déclaration manuelle ni titre/SHA isolé ne remplace OriginLink(provider). Offre sélectionnée et consentement exact revalidés ; aucune acquisition implicite depuis les préférences legacy. |
| Publication et reprise | `core/canonical_publication.py`, `core/canonical_recovery.py` ; `test_core_p0_3171_atomic_publication_v14.py`, tests de crash/reprise | Réception finale et SHA/Placement/OriginLink publiés sous les gardes Core ; un ACSM ou HTTP seul ne vaut pas livre. Cela ne prouve pas un fulfillment réel de tous les fournisseurs. |
| Sync d'ouverture et explicite | `core/sync_coordination.py`, PR #3653 ; `test_core_p0_3171_opening_convergence_executor.py` | Même exécuteur sous verrou, deuxième ouverture zéro GET dans les tests ; les parcours spécialisés legacy subsistent tant que leur migration n'est pas reçue. |
| Ressources et offres téléchargeables v2 | `core/rights_snapshot_read.py`, `core/canonical_selected_offers.py`, `core/canonical_selected_delivery.py` ; #3730/#3738 | Le même exécuteur consomme les observations v2 et candidats des adaptateurs ; absence de droit descriptif admise sous capacité positive. Les tests synthétiques ne prouvent pas la réception terrain des six Numilog. |
| Consentement persistant et révocable par compte-source | `core/source_sync_consent.py`, protocole optionnel `SourceSyncConsentBroker`, `gui/source_sync_consent_controls.py` ; #3739/#3740 | ON/OFF et génération/CAS, profil/connexion/compte isolés. Aucun ancien grant étendu implicitement ; réglage non migré = choix explicite source. UI par droit supprimée. Compatibilité des sources non migrées et autres anciens parcours encore présents. |
| Transfert physique ponctuel A→B→C | `core/canonical_transfer.py`, vrai `LibraryService.materialize_to_identity` ; `test_core_p1_3275_canonical_transfer_v14.py`, `test_core_p1_3275_live_canonical_transfer.py` | Les tests synthétiques SQLite/FS vérifient 1 Artifact, 3 Placements et 8 liens ; ils ne démontrent pas une recette Kobo/ADEPT réelle. |

**Migration et réception distinctes :** la déduplication physique après placement suit le pipeline #3719/#3185 et l’arbitrage #8776 avec conservation des origines et classification explicite des historiques ; une règle normative ou des fixtures ne sont pas une campagne réelle autorisée. `entitlements`, `acquisition_ledger` et `backup_items` existent toujours. Le chemin canonique n'écrit pas `backup_items` et ne s'en sert pas pour établir la présence ou le droit ; des lecteurs/writers spécialisés Kobo et gardes conservatoires restent à remplacer dans [#3196](https://github.com/pzia/cifereca/issues/3196), sans perdre leurs preuves historiques. Ne pas supprimer la table, désactiver les droits ou retirer un garde de fichiers sous prétexte que le nouveau moteur est intégré. Le nombre d'éléments d'un manifest legacy ne prouve pas le nombre de SourceReferences admises.

**Réception encore ouverte :** [#3171](https://github.com/pzia/cifereca/issues/3171) conserve la convergence et la recette fournisseurs/ACSM ; [#3642](https://github.com/pzia/cifereca/issues/3642) le cycle sûr sur le volume Ubuntu réel ; [#3197](https://github.com/pzia/cifereca/issues/3197)/[#3118](https://github.com/pzia/cifereca/issues/3118) les prêts et scopes ; [#976](https://github.com/pzia/cifereca/issues/976)/[#3228](https://github.com/pzia/cifereca/issues/3228) les cas ADEPT/BnF. [#2797](https://github.com/pzia/cifereca/issues/2797)/[#2847](https://github.com/pzia/cifereca/issues/2847)/[#3185](https://github.com/pzia/cifereca/issues/3185) gardent le rattrapage et les mutations sûres, [#3275](https://github.com/pzia/cifereca/issues/3275) les transferts et leur réception. Consulter les HEAD/CI des PR ouvertes : aucune tranche en cours ne doit être présumée intégrée.

Les anciens guides [projection backup](CORE-P1-3196-BACKUP-PROJECTION-AUDIT.md), [Kobo réconciliation](KOBO-LOCAL-RECONCILIATION.md), [matérialisation confirmée](SOURCE-MATERIALIZATION-CONFIRMATION.md), [prêts](CORE-P1-3119-LOAN-INVENTORY-CONTRACT.md) et [catalogue](CORE-P1-2385-CATALOGUE-INVENTORY-CONTRACT.md) décrivent des opérations **historiques/partielles** ; ils restent utilisables localement tant que les parcours existent, mais **ne remplacent pas le contrat directeur**.

## 5. Arbre actuel, tests et simulation

- Core applicatif : **src/cifereca/** ; moteur général sous core/, interface publique sous plugin_api/, CoreUI sous gui/ et builtin_ui/.
- **src/cifereca/plugins/** est le framework/loader/manager, **pas** le dépôt des plugins fonctionnels.
- Plugins fonctionnels et leurs tests fournisseur : **src/plugins/** ; le répertoire racine plugins/ n'est pas une source active.
- Paris : **src/plugins/provider-paris/** ; le répertoire src/cifereca/paris/ est absent du tree actuel. src/cifereca/kobo/ garde de l'orchestration résiduelle Core.
- Tests Core et invariants : tests/ ; simulation fonctionnelle **déjà existante** : simulation/ ; environnements/ sert aux dépendances machines, GTK et runtime.

Voir [SIMULATION.md](SIMULATION.md), [TEST-ORGANIZATION.md](TEST-ORGANIZATION.md) et [RATIONALIZATION-STATUS.md](RATIONALIZATION-STATUS.md).

**Recette cible** : ≥2 faux providers interchangeables et adaptateurs réels, 0/1/N, même droit/édition sur branches différentes, 2 comptes/profils avec SHA égal et droits distincts, même titre/SHA divergents, inventaires partiels, transfert A→B→C et huit liens persistés, suppression B/C, import manuel, ADEPT, conversion, fichier déplacé, crash FS/SQLite et seconde Sync sans mutation/téléchargement inutile. Ces exigences ne sont **pas** des affirmations de tests déjà passés.

## Données de profils : visibilité commune (décision 08/11/2026)

Les données métier de tous les profils sont consultables par tous les utilisateurs de l'installation ; un profil est un contexte/filtres, pas une ACL de lecture. La provenance et la titularité exactes demeurent visibles ; les secrets d'authentification et les opérations mutatrices auprès des fournisseurs conservent leurs contrôles distincts. Contrat détaillé : [PROFILE-DATA-SHARING.md](PROFILE-DATA-SHARING.md) (#2385, #3104, #4761, #4662).

## Origines locales et surfaces de catalogue (#4030)

Le rapprochement documentaire C ne peut ni attribuer une origine provider/ADEPT ni faire autorité pour un droit/GET. Un fournisseur peut exposer plusieurs surfaces (public/achats/prêts), avec consentement, portée et couverture indépendants. Priorité publique à **preuve égale seulement** ; aucun rapprochement titre/ISBN/SHA ne remplace la provenance A/B exacte. Voir [contrat de taxonomie #4030](CORE-P0-4030-ORIGIN-SURFACE-TAXONOMY.md).
