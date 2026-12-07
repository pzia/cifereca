# #1313 — recette transverse native Status / Diagnostics

## Portée et verdicts

SHA exact obligatoire, données exclusivement synthétiques, aucune connexion fournisseur ou LLM, aucune capture brute publiée. Le banc E2E existant exécute le contrat Status (4 tests sans skip) et le client AT-SPI dans un processus distinct aux échelles GTK réellement constatées 1 et 2. Le probe ne publie que des verdicts fermés, jamais les noms des événements. Les tests XTEST existants restent bloquants. Cette recette ne démontre ni parole Orca ni transition d'échelle entre moniteurs.

## Recette desktop (Orca et multi-sorties simultanées)

Utiliser un bureau isolé avec GTK4, libadwaita, GI, AT-SPI, Orca, deux sorties réelles ou virtuelles simultanées et, pour la transition d'échelle, un compositeur capable d'échelles distinctes par sortie. Ne pas utiliser un seul Xvfb agrandi ou deux sessions Xvfb comme preuve de multi-écran. Aucune donnée utilisateur, aucun fournisseur réel. Sur le même checkout exact, avec les dépendances E2E :

```sh
export PYTHONPATH=src:e2e:src/plugins/status-page:src/plugins/diagnostics-page
GTK_A11Y=atspi NO_AT_BRIDGE=0 python3 e2e/observability_atspi_probe.py --desktop
```

Démarrer Orca dans cette même session (pas dans un nouveau bus D-Bus). Vérifier au clavier Tab/Maj+Tab/Entrée/Espace : Status, contrôle local, navigation Diagnostics, titres, filtres, sélection d'au moins deux événements distincts, compteur, annonce d'état/erreur, retour de focus, export local et absence d'annonce trompeuse. Consigner ce qui a réellement été prononcé, uniquement sous forme de booléens par assertion et de codes d'écart fermés ; ne pas publier de journal vocal brut. Le fixture desktop Status fournit une observation de stockage fictive, sans compte ni accès réseau ; les scopes et transitions sont exercés séparément par les quatre tests Status natifs.

Placer la fenêtre sur A, sélectionner un événement, noter l'échelle et le nombre de sorties observés par GDK. Déplacer sur B, maximiser/restaurer, revenir sur A. Vérifier deux sorties simultanées, transition d'échelle réelle (A→B→A), sélection/onglet/focus et consentement conservés, accès clavier aux contrôles, rapport long, défilement, copie/export, absence de débordement. Le probe desktop émet uniquement nombre de sorties, index GDK et échelle lors d'un changement ; il ne valide pas automatiquement les observations humaines. Recette sur la vraie MainWindow en complément si disponible.

Pour chaque axe : PASS uniquement avec observation effective; FAIL si assertion concrète violée; NON EXERCÉ si Orca, bus, compositeur, deuxième sortie ou échelles distinctes absents. Aucune conclusion de terrain à partir des fixtures.
