# Personnalisation de Recherche — #2311

Contribution publique déclarative `meta.bundle`, capacité canonique
`ui.search.preferences.v1` (contrat public `cifereca.plugin_api.search_preferences`).
Sans entrypoint, broker, accès aux résultats, préférences, stockage ou réseau.
Le CoreUI résout une seule contribution active par capacité, sans identifiant de
package codé en dur. Absence, ambiguïté ou désactivation : ordre historique,
aucune exclusion. Pas de page Jeunesse.

Le filtre strict est une action explicite sur un lot admis. Il est réinitialisé
à chaque nouvelle requête ou révocation du témoin canonique. Les résultats
inconnus ou incompatibles restent visibles par défaut.
