# Reçu local — incrément Brotli, 04/12/2026

Worker du commit fa5c845271190342d1df051c4f5a75f462b41153, blob
29ab8358276d7c64fbbe9ffcaeac8ef4af5c6d16 vérifié à l'identique
par git hash-object. Python système Linux, libbrotlidec.so.1, worker réel
-I --provider-health-replay, sans changement de seccomp/CPU/RLIMIT_AS.

15/15 scénarios locaux PASS : identité, Brotli nominal, invalide,
tronqué, suffixe, gzip refusé, extension identity refusée, flux vide
invalide, flux Brotli vide valide, sortie exactement 4 Mio, 4 Mio + 1,
agrégat exactement 4 Mio, agrégat dépassé, fichier et import socket
refusés après consommation. Fixtures produites localement par Brotli 1.2.
Les tests versionnés couvrent aussi la distinction archive transport/
buffered, encodages ambigus et l'accès direct refusé ; ceux-ci ne sont
pas déclarés exécutés localement (pas de checkout complet).
Le module système est optionnel : absence => unknown, tests positifs
non qualifiables sans la bibliothèque. Packaging et CI à recevoir.
La PR #8643 conserve son HEAD vert fd8d0ae5dc5a ; staging distinct,
aucune nouvelle campagne CI dans cette passe, aucun merge/PU/release.
