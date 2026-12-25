# Handoff contractuel amont — diagnostic du backend ACSM natif

Référence Cifereca : **#8745**. Document de demande d’évolution, **pas un contrat v8 existant** et pas la preuve qu’un ticket amont a été créé.

## Constat et frontière actuelle

Le retour terrain 0.13.6 / contrat 8 présente `ACSM.available=false`, `libgourou_available=false` et `tool=null` alors que plusieurs profils sont `fetch_capable`. Le contrat d’intégration Cifereca 1.3 documente `capabilities.download.acsm.available` et `capabilities.adept.fetch_capable_profiles`, mais ne définit pas la sémantique de `libgourou_available`, de `tool` ou d’une taxonomie des causes natives.

Cifereca conserve donc le code local générique `unsupported_format`. Il ne déduit ni lien cassé, ni cible inaccessible, ni montage manquant, ni dépendance absente depuis ces champs, un chemin, un code de sortie ou un message libre. Les champs natifs non documentés ne sont pas copiés dans les événements publics.

Le conseil Diagnostics est volontairement générique et non destructeur : consulter localement les chemins et montages avec `namei`, `readlink` et `findmnt`, puis l’état des outils avec `kobo-adept tools status --json`, avant toute réinstallation ou modification de profil. Cifereca ne lance aucune de ces commandes automatiquement et ne monte, ne compile ni ne réinitialise rien. Leur disponibilité et leur sortie réelle restent à qualifier sur le poste.

## Évolution demandée au producteur Kobo-Adept

Publier dans une version négociée de `capabilities` ou de `status` :

1. un état fermé du backend ACSM, par exemple `available`, `unavailable`, `unresolved` et `unknown`, avec une sémantique explicite de l’absence de champ et de `null` ;
2. si et seulement si la cause est attestée par le producteur, une cause fermée distincte : exécutable introuvable, lien cassé, cible inaccessible, non exécutable, chargeur/dépendance ou montage manquant ;
3. un identifiant opaque et stable de l’outil concerné, jamais son chemin absolu, ses arguments, son environnement ou sa sortie brute ;
4. la portée exacte de l’observation : backend global ou profil précis, sans déduire la non-admissibilité d’un profil de l’indisponibilité du backend, ni l’inverse ;
5. les garanties de lecture seule, de budget de réponse et de confidentialité déjà applicables aux autres probes.

Tant que cette surface n’est pas documentée et négociée, les consommateurs doivent conserver `unsupported_format` ou un état `unknown`, sans inventer de cause plus précise. Une évolution du numéro de version seul ne suffit pas à activer ces distinctions.
