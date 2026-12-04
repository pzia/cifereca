# #6672 / #8642 — pilote PNB : incrément 1 (03/12/2026)

Base exacte : `6342a69560ef56e52514835cf6279b9b83897cc2`. Paris : 13 modules Python racine / 251 097 octets ; BiblioAccess : 13 / 187 154 octets. Mesure des fichiers de production racine, hors tests. Ce lot ne prétend pas mesurer une réduction globale AST ni clôturer les tickets.

## API App — preuves et limites

Source [Thorium Reader, blob 5f45bd498621ec8c20121787848d37702d7c2eac](https://github.com/edrlab/thorium-reader/blob/develop/src/main/redux/sagas/apiapp.ts), arbre develop 692db8d80b285fe15c099774db1bc8d8b99830f7 : GET `https://pnb-app.centprod.com/v1/pnb-app/json/librarySearch` (quickSearch, pagination.sortBy=NAME, pagination.sortOrder=DESCENDING), sélection de `begin[]` avec GLN, nom, opérateur PROVIDER et URL de service. GET `getInitialisationToken?library=<GLN>`, signé avec en-têtes d'identification applicative et HMAC ; aucun secret réutilisé. GET URL établissement : discovery JSON avec get_token, refresh_token, resources[].endpoint/version/code. GET endpoint des prêts : tableau loans[], loanhLink, standardTitle et métadonnées ; Thorium ajoute userAgentId puis construit des publications OPDS de type LCP. Ce code ne prouve ni complétude, ni pagination des prêts, ni traitement ACSM, ni accès pour Cifereca, ni support BiblioAccess. Ne pas reproduire sa réécriture de lien ou son retour vide après rejet. Méthodes token, statuts exacts et scopes restent à qualifier. Aucun appel fournisseur effectué. [ABF](https://www.abf.asso.fr/162/196/865/ABF/pnb-un-dispositif-ouvert-interprofessionnel-au-service-de-la-lecture-du-livre-numerique) confirme distinction interface lecteur ; [SLF](https://guide.syndicat-librairie.fr/marches-publics/le-pret-numerique-en-bibliotheque) décrit contrat et identifiants professionnels séparés. Pas de code tiers ni d'identifiants applicatifs importés.

## Réalisation

- Paris : extraction du relevé HTML des ancres et formulaires d'emprunt dans un module préfixé fournisseur, sans modifier la sélection, la validation d'origine, la preuve CanLoan ni la navigation.
- BiblioAccess : extraction de la lecture structurelle ACSM du module d'observations multirôle ; façade historique conservée ; chemin de livraison utilise le module dédié.
- Primitive neutre de lecture du callback de permission existant, utilisée dans les deux parcours ; mêmes erreurs spécifiques, mêmes appels, aucun nouveau droit, aucun changement de transport. None reste le mode ABI historique, pas une preuve d'admission.
- Les modules ont des noms top-level distincts pour éviter les collisions de chargeur (#7753). Packaging et tests à qualifier. #8506 : séparation par responsabilité et pas de package générique de nom global ; convention provisoire jusqu'à qualification du loader.
- Aucun changement des chemins ListLoans/MyLoans, de leurs preuves #8540, ni de la politique de redirections, staging, cookies ou DRM. Paris sélectionne un parcours potentiellement mutateur et utilise un fd épinglé ; BiblioAccess consomme une offre MyLoans credential-free avec taille et XML spécifiques. Pas de fusion de ces politiques.

## Suite

Rejeu existant provider_health_replay à examiner ; étendre l'isolation aux domaines actifs catalogue/détails/prêts, vérifier fixtures de parité 0/1/N et erreurs. Qualifier authentification API App par établissement sans secret tiers ni réseau privé ; #2056 illustre external_sso/native_form distincts. NO-GO provisoire pour provider générique actif, faute de deux établissements API App attestés et de contrat Cifereca autorisé. Aucun PU, aucune release, aucune clôture. Tests locaux complets non exécutés faute de checkout ; gates CI à réceptionner au HEAD exact.
