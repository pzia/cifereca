# Reçu local du 04/12/2026 — #6672 / #8642

Commit code ab2cb7b8d6135b995d4fabb3fa874795be2b920e.
Trois fichiers copiés localement et comparés par git hash-object :
- notice_consolidator_worker.py 227818829012b77c292a3ce4839f660561e82d3c
- cifereca_paris_health_replay.py 6c420c99ec24aa22a97fbf7edf8fdc9971b48a7c
- cifereca_paris_scraping_loans.py a02d080659cade5f0149d954c2fd2f6ee14ea2e8

Résultat effectif : **24/24 PASS**, Python système 3.13.5, seccomp réel,
worker lancé avec -I et --provider-health-replay, limites historiques intactes.
3 inventaires physiques historiques, 5 nouveaux inventaires descriptifs
(numériques 0/1/N et mixtes), 12 refus Paris (ancien digest numérique,
ordre, emprunteur, bande excédentaire/manquante, pagination, doublon,
identifiants, 403/429/302, origine), compte lié exact, mode invalide,
2 refus fichier/import socket après consommation de la bande.
Référence précédente : reçu 31/31 et 47 591 comparaisons calendaires
déclarés dans 950bff25e98b, non rejoués dans cette passe.
La matrice 33 cas et les 9 cas supplémentaires d'intégration/dénis sont
versionnés pour CI ; ils ne sont pas déclarés intégralement exécutés localement.
Pas de checkout complet, ni capture terrain, ni qualification installée.
Le résultat inventaire ne vaut jamais équivalence de l'auteur, du DRM,
des droits ou de la disponibilité. Pas de relâchement des gardes.
La portée primaire/alias et les bandes d'enrichissement supplémentaires
restent à qualifier en conditions réelles. API App générique NO-GO.
