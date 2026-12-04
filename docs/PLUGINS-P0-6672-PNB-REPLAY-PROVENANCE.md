# #6672 / #8642 — provenance du rejeu et API App (03/12/2026)

Staging non fusionné, incrément 4 après 5134ebd1b82677cf8ebdae8d4ff1b8b648dd9814. #8643 reste au HEAD initial ; sa CI a révélé l'import public corrigé en staging. Aucune nouvelle CI avant lot consolidé.

## Rejeu existant

Le contrat exige un scope archivé exact, un task_ref, un producteur unique, une bande complète ordonnée, un digest initial, les sources installées et un worker confiné. Le producteur HTTP BiblioAccess est provider.biblioaccess alors que le descripteur runtime est biblioaccess.la-rochelle. Support Core générique strictement borné : déclaration littérale optionnelle health_replay_producer sur la classe installée, défaut historique inchangé, un nom exact validé et revérifié après le worker. Pas d'alias implicite, pas de wildcard ni de relâchement du scope/de la bande/de la preuve. La Rochelle enregistre les quatre modules de rejeu purs ; six cas d'intégration synthétiques (dont 0/1/N, producteur étranger, bande excédentaire, pagination) sont ajoutés, mais **non exécutés localement** faute de checkout. La qualification de l'isolement réel et des captures historiques reste obligatoire.

Paris : producteur provider.paris vs descripteur paris ; les deux GET ListLoans comprennent serviceCode, token et timestamp dynamiques, et userUniqueIdentifier exact. Un sélecteur futur devra vérifier route et origine, deux branches dans l'ordre, même emprunteur, coordonnées strictement enregistrées (aucun GET, aucune approximation de paramètres, aucune exposition des secrets). **Obstacle indépendant** : le digest actuel inclut l'auteur normalisé, que _enrich_digital_loan_metadata peut tirer du cache ou d'appels de recherche EBOOKS absents de la bande GET. Rejouer seulement les deux ListLoans en comparant ce digest produirait un faux écart. Paris reste non enregistré ; ne pas changer le digest historique ni la projection canonique pour obtenir artificiellement un PASS. Qualifier une preuve descriptive reproductible versionnée avec Core si nécessaire, sans nouvelle autorité, sans modifier les droits ni ajouter un moteur.

## Domaines

Catalogue BiblioAccess déplacé dans biblioaccess_scraping_catalogue (463 lignes, sans import XML/ACSM). Façade historique biblioaccess_observations conservée (14 lignes), transport catalogue appelle désormais directement son domaine ; parseur détails biblioaccess_metadata utilise les coordonnées séparées. Pas de changement volontaire des règles de recherche, zéro explicite, pagination, couverture, droits, liens ou transport. Tests de parité catalogue et packaging encore à recevoir. Paris détails/catalogue restent à isoler proportionnellement.

## API App — éléments corroborés

- [EDRLab 13/06/2022](https://www.edrlab.org/2022/06/13/thorium-reader-simplify-access-ebooks-borrowed-french-library-patrons/) : sélection publique de bibliothèque, authentification, synchronisation des livres déjà empruntés ; sous-ensemble distinct d'OPDS, pas une API universelle de catalogue ou d'acquisition.
- [Thorium 2.1, 17/08/2022](https://www.edrlab.org/2022/08/17/thorium-reader-2-1-released/) et [parcours Paris publié le 17/08/2022](https://www.fluxnumerique.fr/?p=237) : Paris est un établissement API App attesté dans Thorium, import LCPL observé publiquement ; cela ne prouve ni l'accès Cifereca ni la complétude, ni ACSM.
- [Bpi, groupe PNB du 23/06/2026](https://cooperation-ressources-numeriques.bpi.fr/groupe-utilisateurs-pnb-juin-2026/) : intégrations API et OPDS coexistantes ; ne pas les confondre. Aucune preuve équivalente de La Rochelle ou Place des Arts via API App recueillie ici.
- Source code Thorium et endpoints déjà cartographiés dans PLUGINS-P0-6672-PNB-PILOT.md. Les identifiants/signatures applicatifs ne sont pas copiés.

Prototype opt-in : python scripts/pnb_apiapp_offline_probe.py libraries /chemin/local/reponse.json (ou loans). Analyse bornée des structures begin[] / loans[], uniquement comptes et couverture toujours unknown, même zéro. Les liens ne sont ni réécrits, ni suivis, ni affichés. Pas d'identification DRM à partir de la seule forme du lien. Aucune requête, authentification, import de code tiers, activation, extension de droits. Il ne constitue pas un client HTTP API App. NO-GO pour activation du provider générique faute de deuxième établissement/API App et de contrat d'accès attesté.

## Preuves

27 tests locaux PASS sur fichiers de prototype et copie de la fonction de déclaration du producteur (14 + 13) ; pas de checkout complet, DNS GitHub indisponible. Les tests de la fonction sont aussi versionnés avec import de la vraie implémentation pour CI ; le worker réel et l'intégration ne sont pas déclarés PASS. Six cas de rejeu installé ajoutés, pas encore exécutés. Aucun merge, PU, release ou appel fournisseur.
