# Contribuer à Clade

Merci de votre intérêt pour le projet. Ce document explique comment configurer
l'environnement de développement et soumettre des modifications.

---

## Prérequis

- Python 3.11 ou supérieur
- [uv](https://github.com/astral-sh/uv), qui gère l'environnement local et
  lance [tox](https://tox.wiki/) avec [tox-uv](https://github.com/tox-dev/tox-uv)
  par `uvx` : ni l'un ni l'autre n'est à installer
- PyCharm est l'IDE recommandé, mais tout éditeur convient

Pour les tests d'intégration uniquement :

- Une instance PostgreSQL (≥ 14) avec l'extension `ltree` activée
- Une base de données et un utilisateur dédiés (voir [Tests d'intégration](#tests-dintégration) ci-dessous)

---

## Mise en place de l'environnement

```bash
git clone git@gitlab.com:open-works/clade.git
cd clade
uv sync              # ou uv sync -p 3.14 pour choisir l'interpréteur
```

`uv sync` crée `.venv` avec le projet et Django seulement, dans sa dernière
version, puisque le paquet ne fixe pas de borne supérieure. Il n'y a pas
d'extra de développement : l'outillage — linters, vérification des types,
tests, couverture, documentation — passe par tox, jamais par `.venv`, et
chaque environnement tox installe ce dont il a besoin. `uv.lock` reste local
(ignoré par git). Faire pointer l'interpréteur de l'IDE sur `.venv`.

---

## Lancer les vérifications en local

Toutes les vérifications qualité sont orchestrées par tox, lancé par `uvx`
pour que tox et tox-uv soient aussi récents qu'en CI :

```bash
uvx --with tox-uv tox -e pre-push
```

`--with tox-uv` permet à tox d'utiliser uv dès le départ au lieu
d'installer tox-uv lui-même. Dans la suite de ce document, `tox` désigne
`uvx --with tox-uv tox`. Les configurations PyCharm de `.run/` l'appellent
de la même façon.

```bash
tox -e pre-push              # chaîne complète : format + qualité + tests + couverture
tox -e flake8                # flake8 — lint
tox -e black-check           # black — vérification du format
tox -e isort-check           # isort — vérification de l'ordre des imports
tox -e basedpyright          # basedpyright — strict, avec django-stubs
tox -e basedpyright-nostubs  # basedpyright — standard, sans django-stubs
tox -e bandit                # bandit — analyse de sécurité
tox -e interrogate           # interrogate — couverture des docstrings, 100 %
tox -e docs                  # construction Sphinx, avertissements bloquants
tox -e py312                 # pytest — py311 à py314, sur Django 5.2 LTS
tox -e py312-djlatest        # pytest — py312 à py314, sur la dernière version de Django
tox -e coverage              # pytest + rapport de couverture (install éditable)
```

`pre-push` enchaîne : black et isort, les deux contrôles basedpyright,
flake8, les vérifications de format, bandit, interrogate, les tests dans
chaque environnement de `.tox-config/versions.txt` (Django 5.2 LTS sous
Python 3.11 à 3.14, la dernière version de Django sous Python 3.12 à 3.14),
puis la couverture. Il doit passer avant d'ouvrir une merge request, ainsi
que `tox -e integration` (voir [Tests d'intégration](#tests-dintégration)).

### Ce que lance le pipeline

Les minutes de calcul de GitLab sont comptées : le pipeline en fait moins
sur un push vers une branche de travail que sur une merge request.

- Chaque push et chaque merge request : `check:quality` (les deux contrôles
  basedpyright, flake8, black, isort, bandit, interrogate, docs),
  `test:py312` et `test:py314-djlatest`.
- Merge requests, `main`, `staging/*` et tags de version : les sept jobs de
  test ; la couverture sur `main`, sur les merge requests vers `main` et sur
  les tags de version.
- Tags de version : les jobs d'intégration (PostgreSQL, MariaDB), la
  construction du paquet et sa publication.

`pre-push` est la référence complète : le lancer en local plutôt que
compter sur le pipeline pour trouver une erreur.

### Vérification des types

clade livre `py.typed` et est vérifié par basedpyright en deux contrôles,
tous deux bloquants :

- `basedpyright`, avec `django-stubs` : le contrôle de référence, en mode
  strict sur `src/clade`, migrations exclues ;
- `basedpyright-nostubs`, sans eux : mode standard, par
  `.tox-config/pyright-nostubs.json`. Sans les stubs, Django n'est pas typé
  et le mode strict signalerait chacun de ses usages ; le mode standard
  attrape encore le code qui dépend d'un nom que seuls les stubs
  connaissent.

Les réglages sont dans `[tool.basedpyright]` de `pyproject.toml` ; le
contrôle sans stubs ne surcharge que ce qu'il doit. Rien n'est relâché
globalement. Une ligne impossible à typer reçoit l'une de deux formes
d'ignore, chacune avec un commentaire qui dit pourquoi :

- `# pyright: ignore[<règle>]` — une lacune de `django-stubs`, ou une règle
  écartée sur une ligne, pour le contrôle avec les stubs ; elle est
  signalée dès qu'elle ne sert plus (`reportUnnecessaryTypeIgnoreComment`) ;
- `# type: ignore[<règle>]`, avec le nom de règle de pyright — Django lu
  sans stubs, pour le contrôle sans eux seulement ; le contrôle avec les
  stubs ignore ces commentaires.

`tests/` n'est pas vérifié.

### Docstrings

`interrogate` exige une docstring sur chaque classe, fonction et méthode de
`src/clade`, privées comprises : 100 %, migrations exclues. `__init__`, les
méthodes spéciales, les fonctions imbriquées et les classes imbriquées
(`Meta`) ne comptent pas. Les modules non plus : l'en-tête de chaque
fichier du dépôt, tests compris, est un bloc de commentaires qui dit ce
que fait le fichier et quelles décisions et issues il suit, pas une
docstring de module. Les docstrings alimentent la référence de l'API et la
page des rouages internes de la documentation.

### Le marqueur `scale`

Les cas de comptage de requêtes à N = 1 000 (`tests/test_query_counts.py`) et
les cas de grands lots de `tests/test_batching.py` portent le marqueur
`scale`. Leur résultat ne dépend pas de la version de Python et ils durent
plusieurs secondes : ils s'exécutent une fois, dans `py312` et `coverage`,
sur Django 5.2 LTS ; tous les autres environnements, ceux de la dernière
version de Django compris, les désélectionnent. Pour les lancer en local :
`tox -e py312`, ou seuls avec `pytest -m "scale and not integration"`.

Marquer un nouveau test `scale` lorsque son résultat ne dépend pas de la
version de Python et qu'il dure plus de quelques secondes.

### Tests de comptage de requêtes

`tests/test_query_counts.py` fixe chaque chemin d'écriture et de lecture de
clade à un nombre exact d'instructions SQL, et prouve qu'une opération qui
ne doit pas croître avec N envoie le même nombre à N = 10 et N = 1 000.

- Les comptes sont exacts. Une modification qui en change un le met à jour
  dans la même merge request, avec sa raison dans le commentaire qui le
  consigne.
- Quand une optimisation change un compte, garder le test existant et son
  scénario, ajuster le compte, puis ajouter les nouveaux cas.
- Un terme qui dépend du backend — le nombre de lignes qu'une écriture en
  masse envoie par instruction, la façon dont le `CASCADE` de Django met une
  clé étrangère à NULL sur MariaDB — est calculé à partir du backend
  (`clade._batching`, `connection.features`, `connection.ops`), jamais évité
  en gardant N petit.

---

## Tests d'intégration

Les tests d'intégration s'exécutent contre une instance PostgreSQL réelle avec
l'extension `ltree`. Les lancer en local avant une merge request ; le
pipeline les exécute sur les tags de version, sous PostgreSQL et MariaDB
([DQ-011](https://gitlab.com/open-works/clade/-/work_items/32)).

### Configuration PostgreSQL

Se connecter en tant que superutilisateur PostgreSQL et exécuter :

```sql
CREATE USER clade_dev WITH PASSWORD 'votre_mot_de_passe';
CREATE DATABASE clade_test OWNER clade_dev;
\c clade_test
CREATE EXTENSION IF NOT EXISTS ltree;
GRANT ALL PRIVILEGES ON DATABASE clade_test TO clade_dev;
```

Django crée la base de test en clonant `template1`. L'extension `ltree` doit
donc être activée sur `template1` également :

```sql
\c template1
CREATE EXTENSION IF NOT EXISTS ltree;
```

Cette étape requiert les droits superutilisateur et n'est à effectuer qu'une
seule fois par installation PostgreSQL.

Ajouter les lignes suivantes dans `pg_hba.conf` :

```
local  clade_test  clade_dev              password
host   clade_test  clade_dev  127.0.0.1/32  scram-sha-256
```

Recharger ensuite PostgreSQL :

```bash
sudo systemctl reload postgresql
```

### Fichier de configuration local

Créer le fichier `tests/settings_integration_local.py` avec le contenu suivant,
puis remplacer `"votre_mot_de_passe"` par votre mot de passe local :

```python
# =============================================================================
# tests/settings_integration_local.py — Credentials locaux pour les tests d'intégration.
#
# CE FICHIER EST DANS .gitignore — ne jamais le commiter.
# =============================================================================

from tests.settings_integration import *  # noqa: F401, F403

DATABASES["default"]["PASSWORD"] = "votre_mot_de_passe"  # noqa: F405
```

Ce fichier est dans `.gitignore` — ne jamais le commiter.

### Lancer les tests d'intégration

**Local** — utilise `settings_integration_local.py` (credentials dans le fichier) :

```bash
tox -e integration
```

**CI** — utilise `settings_integration.py` (mot de passe via la variable `CLADE_DB_PASSWORD`) :

```bash
CLADE_DB_PASSWORD=votre_mot_de_passe tox -e integration-ci
```

L'environnement `integration-ci` est celui que lance le job
`integrate:postgresql`, avec `CLADE_DB_PASSWORD` déclarée comme variable
masquée dans les paramètres du dépôt. MariaDB n'est vérifié qu'en CI
(`integrate:mariadb`, `tox -e integration-mariadb-ci`).

---

## Benchmarks

La suite de benchmarks (`tests/benchmarks/`, marqueur `benchmark`) mesure la
croissance des opérations de clade avec le nombre de nœuds : écritures et
lectures de parenté sur trois formes d'arbre (chaîne, plat, équilibré), et
sauvegardes et suppressions Affinity sur un groupe direct et sur une
composante de fermeture `shared=True`. Elle s'exécute sur la base PostgreSQL
des tests d'intégration, avec de vrais modèles et de vrais signaux, et ne
produit que des mesures : aucun résultat lent ne fait échouer quoi que ce soit.

Tous les autres environnements la désélectionnent : `tox -e pre-push` ne la
lance jamais.

```bash
tox -e benchmark                          # exécution complète
tox -e benchmark -- -k "flat-1000-"       # une forme et une taille
CLADE_BENCH_BUDGET=1 tox -e benchmark     # moins de rounds, exécution rapide
```

- **Prérequis** : la configuration PostgreSQL et le fichier
  `settings_integration_local.py` décrits dans
  [Tests d'intégration](#tests-dintégration), et `pytest-benchmark` (installé
  par l'environnement tox).
- **Rapport** : `.benchmarks/benchmark.json` (ignoré par git), au format JSON
  de pytest-benchmark. Chaque mesure porte un `extra_info` (`op`, `shape`, `n`,
  `rows`, `queries`) et le rapport consigne le moteur de base de données sous
  `machine_info.clade` ; le nom de la machine en est retiré.
- **Rounds** : une exécution non chronométrée chauffe les caches et compte les
  requêtes, puis autant de rounds que le permet un budget de
  `CLADE_BENCH_BUDGET` secondes (10 par défaut), entre 1 et 10. Chaque round
  s'exécute dans un savepoint annulé ensuite : tous partent du même arbre.
- **Tailles** : N = 100 à 100 000 par pas de √10, soit trois décades. Une
  chaîne est aussi profonde que longue, sa profondeur est donc plafonnée par
  le champ de chemin : clade refuse un chemin plus long que `max_length`, et
  avec le champ par défaut les points les plus profonds de la grille de la
  chaîne sont signalés comme ignorés. La chaîne ne couvre donc jamais les
  deux décades qu'exige une classe de croissance. Les composantes de
  fermeture s'arrêtent à n = 1 000 : elles contiennent n(n−1)/2 lignes.
- **Ordre et compaction** : chaque module compacte ses tables une fois
  construites, hors de la transaction de test (`VACUUM FULL ANALYZE` sur
  PostgreSQL, statistiques seules ailleurs), puis mesure les lectures avant
  les écritures, chaque variante GiST juste après son opération, et en
  dernier les écritures qui réécrivent toute la table. Chaque round d'une
  écriture est annulé, et sur PostgreSQL une écriture annulée laisse des
  versions mortes de lignes : des lectures mesurées après de telles
  écritures parcourraient plus de pages que la table n'en contient. Garder
  cet ordre en ajoutant une opération (`tests/test_bench_order.py` le
  vérifie).
- **Exécutions de référence** : l'exécution de base, avant les optimisations
  d'un jalon, et l'exécution finale, après, sont faites sur la même machine et
  versionnées sous `docs/source/performance/data/`. Le guide de performance
  (`docs/source/concepts/performance.md`) les présente, avec les tableaux qui
  en sont générés sous `docs/source/performance/`.

Pour analyser un rapport — exposant, modèles ajustés et classe de croissance
par opération, forme et moteur, en tableau Markdown, avec en option une figure
SVG par opération — utiliser le script de courbes de croissance. Il ne
demande que la bibliothèque standard ; les figures demandent matplotlib, que
`tox -e growth` installe dans son propre environnement :

```bash
python .tox-config/scripts/growth.py .benchmarks/benchmark.json
tox -e growth -- .benchmarks/benchmark.json --plots figures/
tox -e growth -- --compare BASE.json FINALE.json --output comparaison.md
```

Une classe demande au moins deux décades de N : les séries plus courtes (la
chaîne) sont signalées en *plage insuffisante* (*insufficient range*).
Constante et logarithmique se décident sur la croissance sur toute la plage ;
linéaire et polynomiale sur l'exposant de l'approximation a + b·N^k, qui met
le coût fixe à part.

En CI, le job `benchmark:mariadb` exécute la même suite sur MariaDB
(`tox -e benchmark-mariadb-ci`) uniquement sur les pipelines planifiés dont
la planification définit `CLADE_BENCHMARK=1`, pas sur les tags de version :
une exécution coûte des dizaines de minutes de calcul, et une publication est
validée par les jobs d'intégration. Il ne bloque jamais un pipeline et
conserve le rapport JSON comme artefact.

---

## Nommage des branches

Suivre la stratégie de branches du projet :

```
feature/description-courte  →  update/x.y.z  →  staging/x.y.z  →  main
```

Exemples de noms de branches :
- `feature/lookups-ltree`
- `feature/cas-limite-fratrie`
- `feature/guide-contribution`

---

## Messages de commit

Suivre le format [Conventional Commits](https://www.conventionalcommits.org/fr/) :

```
type(scope): description courte

Corps expliquant pourquoi, et ce que fait le changement.

Refs: #42
```

Types : `feat`, `fix`, `docs`, `chore`, `ci`, `test`, `refactor`, `perf`,
`style`, `build`. Un changement qui rompt l'API publique marque son type
d'un `!` (`feat(checks)!: …`). Chaque commit a un corps et un pied `Refs:` ;
les tests viennent dans leur propre commit, avant le changement qu'ils
couvrent.

---

## Ouvrir une merge request

1. Créer une branche `feature/*` depuis `update/x.y.z`
2. Apporter vos modifications — garder un périmètre ciblé
3. Vérifier que `tox -e pre-push` passe
4. Ouvrir une merge request ciblant `update/x.y.z` sur GitLab avec :
   - Un titre clair suivant la convention de commit
   - Une description expliquant la motivation et l'approche
   - Une référence à l'issue concernée (`Refs #xx`) : les issues sont
     fermées par leur propre commentaire de clôture, pas par la fusion

Le modèle `.gitlab/merge_request_templates/Default.md` liste les
vérifications attendues.

---

## Décisions de conception

Les choix significatifs sont consignés dans des
[issues de décision sur GitLab](https://gitlab.com/open-works/clade/-/issues?label_name=type%3A+decision),
numérotées sur un compteur commun à quatre catégories :

- `DA-NNN` — architecture ;
- `DD-NNN` — conception ;
- `DT-NNN` — technique ;
- `DQ-NNN` — qualité.

Si votre contribution implique un tel choix, ouvrez d'abord une issue de
décision avec le modèle de sa catégorie
(`.gitlab/issue_templates/decision-*.md`), et référencez-la dans votre
merge request. Une décision n'est plus modifiée une fois mise en œuvre :
corrections et suites passent par des commentaires.

---

## Code de conduite

Tous les contributeurs sont tenus de respecter le
[Code de Conduite](CODE_DE_CONDUITE.md).
