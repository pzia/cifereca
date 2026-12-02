# Capitalisation STOCK — archives #741 et #2141

Revue historique bornée au 02/12/2026, sur les corpus des deux issues closes.
Ne vaut ni admission de compactage, ni autorisation de purge, ni nouvelle
recette terrain. Les traces originales de comptes et captures privées ne
sont ni copiées ni demandées (#1143).

## #741 — Jeunesse, archive P3 et non produit actif

Décision de clôture du 19/10, puis arbitrage du 05/11 : l'ancienne page
Jeunesse et le package youth-catalog sont retirés (#2318) ; Usborne et
BookTrust sont retirés (#957). La clôture completed concerne uniquement
l'archivage, pas la réalisation intégrale du P1 historique. Le remplacement
produit est la personnalisation de Recherche générale (#2311 P2) par profil,
langues et âge ; preuves bibliographiques #4530 et raccords #4531.
Pas de réactivation implicite, collecte, réinstallation ni nettoyage de
caches/archives utilisateur. Historique canonique : [README du package au
commit figé](https://github.com/pzia/cifereca/blob/9e83e3c3347e6fc840d5acf12a28e9507dc3c193/src/plugins/youth-catalog/README.md).
Les anciens contrats catalog.youth / ui.page.youth et les fixtures
simulation/plugin_scenarios.py, simulation/PLUGIN_COVERAGE.md,
simulation/tests/test_youth_catalog_age_cases.py et e2e/youth_page_probe.py
sont des références historiques, pas des entrées à réintroduire en production.
Satellites #781/#923/#959/#1028/#1029/#944/#950/#951/#952 not_planned ;
archives #2354/#2355 completed. Décisions sources : #741/6262250220,
6265830966, 6651105359 et 6105892908.

Contrats utiles au remplacement : âge publié avec type (éditeur, recommandé,
lecture, intérêt), libellé original, source, bornes et incertitude ; une
inférence n'est pas une attestation. UI simple « 10 ans et + », détail de
provenance, sens de la borne à arbitrer. Pas d'âge dérivé mécaniquement des
sujets ou catégories, pas de rapprochement d'éditions par titre seul ;
ISBN-13 = préfixe 978/979 et checksum, ISBN-10 canonique, EAN de jeux exclus
(#933/#935/#938) ; en absence d'ISBN, identifier par source/URL sans
fabriquer un ISBN. Enrichissement bibliographique distinct de la preuve
d'âge, cache par identité, panne sans destruction du cache, action distante
explicite et pas de réseau implicite à la consultation.

Preuves historiques, non gates actuelles :
- #918, PR CI 38023166480 et E2E 38023166470 SUCCESS : 8/8 scénarios,
  82/82 captures vérifiées, GTK/Xvfb 1024/1366, transport synthétique.
  Deux profils, provenance contradictoire, éditions homonymes, clavier,
  cache et panne 503 ; action Bibliothèque, diagnostic et qualification
  HTTPS encore incomplets au verdict UX du 10/10 (#741/6093777386).
- Milan 37976230481 : NO_VERIFIED_NOTICE, un GET public, zéro notice,
  aucune fiche produit demandée. Diagnostic ultérieur du 09/10 au SHA
  4859170705b99586e8c68c33c4562abd56e5a856 : BLOCKED, HTTP 200,
  30 liens produit, zéro produit reconnu, zéro requête détail. Pas de
  preuve de catalogue vide, ni de forme exacte du HTML. #741/6087472217
  et 6088386662.
- École des loisirs : protocole borné à un GET, pas de crawl, ISBN et
  provenance contrôlés également au niveau du rapport. #914/#931/#935/#938
  intégrées ; aucun PASS public reçu au handoff #741/6094234854.
  Le protocole historique est décrit dans [YOUTH-LIVE-SOURCE-QUALIFICATION.md](YOUTH-LIVE-SOURCE-QUALIFICATION.md).
  Il n'autorise pas de relance aujourd'hui ; fixtures et HTTP réel distincts,
  pas de contournement CAPTCHA/403/429 ni répétition automatique.

## #2141 — Synchronisation, densité et hiérarchie GTK

Clôture administrative historique du 20/10/2026 ; les preuves conservées
ne démontrent pas une acceptation utilisateur finale. Contrat de lecture
et mesures dans [SYNC_FIRST_FOLD_P0_2141.md](ux/SYNC_FIRST_FOLD_P0_2141.md).
Le retour post-release du 19/10 signalait encore vide horizontal, commandes
larges, catalogues non synchronisables prioritaires, perte de contexte au
scroll, alertes pâles. La ligne de consentement Numilog initialement
suspectée absente était bien présente sur une capture complémentaire ;
seule sa lisibilité et la saillance de l'échec restaient en cause.
Ne pas transformer le soupçon infirmé en bug fonctionnel.
Sources #2141/6274083044, 6275237265, 6275441541, 6275546767, 6288893388.

Contrats à conserver : comptes synchronisables avant catalogues publics
consultables ; état global puis compte clairement délimité, action
principale de taille naturelle, outils regroupés par intention, alertes
bloquantes visibles et contexte source conservé au scroll. Notices/droits
distincts de sauvegarde/acquisition locale, audit en lecture seule,
autorisation et annulation explicites, identité stricte, aucune tâche
déclenchée par le rendu. #2024 inchangé. Comparer cartes pleine largeur à
deux zones internes adaptatives et deux cartes côte à côte ; repli une
colonne quand nécessaire, pas de compression de texte ni largeur fixe
arbitraire. Vérifier 1280–1366 effectivement alloués, grande police,
760/1024/1600, clavier, focus, scroll, comptes homonymes, états longs,
partiels, erreurs et notification qui ne masque pas une commande.

Preuve terrain #2141/6290355920 : l'avertissement Kobo concernait la phase
backup/acquisition partial, tandis que source-sync notices réussissait ;
cause détaillée du partial non établie, TaskRunner success ne prouve pas
une acquisition autorisée. Un rendu UTC sans conversion locale était
corroboré par un décalage de deux heures. #2505 fusionnée 96f394f :
conversion ISO avec fuseau vers heure locale, ISO naïf non interprété,
gates SUCCESS. #2507 fusionnée 0e4c5f9 : panneaux/en-têtes séparés, sans
nouveaux callbacks. #2522 expansion horizontale fusionnée ; comparaison
visuelle après correctif non reçue dans cette revue (#2141/6290678433,
6295392058). #2473/#2486/#2488/#2489/#2490 : tranches ordre des sources,
régression post-merge corrigée, visibilité et priorité des alertes et
contexte de scroll ; gates techniques ne valant pas recette utilisateur.

Recette GTK privée du 20/10 (#2141/6294880641, 6295392058) :
Debian 13, GTK 4.18.6, libadwaita 1.7.6, PyGObject 3.50.0, X11/XTEST,
11/11 harnais PASS, fixture synthétique sur base 79990b1. Quatre captures
vraie MainWindow : 1280×850 demandé, 1270×840 alloué, police normale/grande,
transition et outils dépliés. Panneaux mieux séparés, mais outils et
descriptions à gauche, espace droit inutilisé. Mesure outils dépliés :
viewport 1051×577, 11 cartes / 34 lignes, scroll 7,94 viewports,
1 action principale entièrement visible. Compteurs non assimilables à
cliquabilité ou lisibilité. E2E complet échoué ensuite à 760 px ;
pas de PASS global ni de mesure post-#2522. Aucun PNG ni journal brut
publié. Environnement machine réutilisable :
[cache GTK Debian 13](https://github.com/pzia/cifereca/releases/tag/gtk4-debian13-trixie-amd64-20261020),
261 .deb, 115532940 octets, SHA256
994827c014446ffdd37016a18c4e457ef2ad225a1de84f9c738efc23f60324e4,
workflow 39458209715 SUCCESS ; guide environnements/openai-chat-debian/GITHUB_RELEASE_CACHE.md.
Ne pas installer ces paquets sur Ubuntu. Ressource machine, non preuve
d'acceptation UX.

## Réception STOCK

La capitalisation conserve les décisions et limites identifiées dans les
sources historiques examinées. Elle ne remplace pas la vérification
exhaustive du périmètre public/inactif, des références ouvertes, des
manifestes natifs ni de la stabilité des snapshots. Les deux tickets
restent clos ; aucun PU, aucune modification produit, aucun appel
fournisseur ni mutation de données réelles.
