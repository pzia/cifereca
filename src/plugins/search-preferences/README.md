# Personnalisation de Recherche — #2311

Contribution publique déclarative `meta.bundle`, capacité `ui.search.preferences/1`.
Sans entrypoint, sans broker, sans accès aux résultats, aux préférences, au stockage
ou au réseau. La sélection du plugin est celle du gestionnaire habituel. Le
CoreUI reste propriétaire de l'interface et du traitement local. Absence ou
désactivation : ordre historique, aucune exclusion. Pas de page Jeunesse.

Le filtre strict est une action explicite sur un lot admis et est réinitialisé
à chaque nouvelle requête ou révocation du témoin canonique. Les résultats
inconnus ou incompatibles restent visibles par défaut.
