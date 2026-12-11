# Diseño de las capas silver y gold

Fecha: 9 de diciembre de 2026 · Silver: aprobado e implementado · Gold: rediseñado y aprobado el 11 de diciembre de 2026

## Para qué

El ETL ya baja cada día los datos y precios de las cartas de la 4.ª generación a la capa bronze, tal cual los devuelve la API, sin transformar. El objetivo principal del proyecto es estudiar la **evolución de los precios** de las cartas. Además, se quiere saber qué cartas se mueven más, qué Pokémon y colecciones valen más, y si una carta es más barata en EE. UU. o en Europa.

- **Silver** convierte el JSON de bronze en tablas limpias, tipadas y unidas por ids.
- **Gold** construye, a partir de silver, las tablas que responden a esas preguntas.

Se implementa en dos fases, cada una en su propia rama y pull request: primero silver y después gold.

## Objetivos

- Silver guarda los datos fijos (cartas, colecciones, Pokémon) **una sola vez** y cada día añade solo los precios y las cartas nuevas. Es la idea original del equipo.
- Las cartas sin precio **no se borran**: se marcan con `has_price = false`.
- El nombre de cada Pokémon sale de la **Pokédex** (PokéAPI), no de los nombres de las cartas.
- Gold muestra evolución **desde el primer día**, gracias a las medias de 1, 7 y 30 días de Cardmarket, y una evolución real a medida que se acumulan las fotos diarias.
- Ejecutar cualquier etapa dos veces el mismo día no duplica nada.

## Fuera de alcance

- Ataques, debilidades, resistencias y coste de retirada: se quedan solo en bronze. Si algún día se necesitan, se pueden sacar del JSON de bronze.
- Programar la ejecución diaria (cron o similar): es otro trabajo.
- Dashboards o gráficos: gold deja las tablas listas, pero no las dibuja.

## Qué no puede pasar

- Que las uniones se hagan por nombre en vez de por id.
- Que se pierdan datos de bronze o se modifiquen días anteriores.
- Que una carta con dos Pokémon (Tag Team) cuente dos veces dentro de un mismo total de precios por colección.

## Decisiones tomadas por el equipo

| Tema | Decisión |
|---|---|
| Precio de referencia | `trend` de Cardmarket, en EUR |
| Gold | Lo mínimo indispensable y flexible: tres vistas generales de las que sale cualquier gráfico o modelo (ver Fase 2) |
| Ataques y similares | Fuera de silver |
| Nombres de Pokémon | Desde la Pokédex (PokéAPI), por número |
| Cómo se transforma | **Opción C**: SQL dentro de Postgres (`INSERT … SELECT … FROM bronze.raw_cards`). Python solo lanza el SQL y hace las llamadas a APIs externas |

### Alternativas consideradas para la transformación

| Opción | Resumen | Por qué no / por qué sí |
|---|---|---|
| A. Python lee los ficheros JSON | Igual que la carga de bronze | Repite trabajo que bronze ya hizo, y los ficheros solo están en el ordenador que extrajo los datos |
| B. Python lee `bronze.raw_cards` y transforma en Python | Todo el código en Python | Los datos salen de Postgres y vuelven a entrar: más código y más lento |
| **C. SQL dentro de Postgres** | `silver.sql` / `gold.sql` con `INSERT … SELECT` | **Elegida**: menos código, rápida, transaccional y como se trabaja en la industria (dbt) |

## Datos de partida (ejecución del 9 de diciembre de 2026, Pokédex 387–493)

- 2.221 filas en `bronze.raw_cards`, que son 2.203 cartas distintas. Las 18 de diferencia se deben a 29 cartas con varios Pokémon que salen una vez por cada uno.
- 127 colecciones. 1.810 cartas con algún precio.
- Cuando una carta tiene bloque `cardmarket`, su `trend` nunca es nulo ni 0. 72 cartas tienen solo Cardmarket y 18 solo TCGPlayer; estas 18 no tienen precio de referencia.
- 5 números de Pokédex fuera del rango 387–493 aparecen en cartas compartidas (por ejemplo, Melmetal, 809).
- Forma del bloque `pricing` del JSON de cada carta:
  - `cardmarket`: `unit` (EUR), `updated`, `idProduct`, `avg`, `low`, `trend`, `avg1`, `avg7`, `avg30`, y los mismos con sufijo `-holo` (`avg-holo`, `low-holo`, `trend-holo`, `avg1-holo`, `avg7-holo`, `avg30-holo`).
  - `tcgplayer`: `unit` (USD), `updated`, y un objeto por variante (`normal`, `holofoil`, `reverse-holofoil`…) con `productId`, `lowPrice`, `midPrice`, `highPrice`, `marketPrice` y `directLowPrice`.
  - Cualquiera de los dos bloques puede faltar o ser `null`.

## Fase 1: silver

### Nuevas fuentes en bronze

Los datos que vienen de fuera se guardan siempre en bronze tal cual, como hace ya el proyecto.

- **`bronze.raw_pokemon`** (`dex_id` PK, `fetched_at`, `payload` JSONB). Guarda la respuesta de `GET https://pokeapi.co/api/v2/pokemon-species/<dex_id>`.
  - Solo se piden los números que aparecen en `dexId` de alguna carta de bronze y que aún no están en esta tabla. La primera vez son unas 112 peticiones; después, casi ninguna.
  - Se hace en la etapa **bronze**, en un cliente nuevo `clients/pokeapi.py`, con las mismas reglas que el cliente de TCGdex: reintentos y pausa entre peticiones.
  - Si una petición falla, se registra en el log y se reintenta en la siguiente ejecución. No para el ETL.
  - **Esto toca código de bronze, que escribió otro compañero.** Hay que avisarle en el pull request.

### Tablas (fichero `database/silver.sql`, idempotente como `bronze.sql`)

| Tabla | Clave | Columnas | Cómo se rellena |
|---|---|---|---|
| `silver.pokemon` | `dex_id` | `name` (puede ser nulo), `loaded_at` | Un número por cada `dexId` que aparezca en alguna carta. `name` es el nombre en inglés de `names[]` de PokéAPI (por ejemplo, "Lucario"). Si aún no hay respuesta de PokéAPI, la fila se crea con `name` nulo y se completa en una ejecución posterior |
| `silver.sets` | `set_id` | `name`, `card_count_total`, `card_count_official`, `first_seen` | Se insertan solo las colecciones nuevas |
| `silver.cards` | `card_id` | `name`, `set_id` → sets, `local_id`, `category`, `rarity`, `hp` (entero), `types` (text[]), `stage`, `has_price`, `first_seen`, `last_seen` | Las cartas nuevas se insertan. En las existentes **solo** se actualizan `has_price` y `last_seen`, porque una carta puede tener precio más adelante |
| `silver.card_pokemon` | (`card_id`, `dex_id`) | `card_id` → cards, `dex_id` → pokemon | Una fila por cada elemento de `dexId` de la carta |
| `silver.card_prices` | (`card_id`, `price_date`, `market`, `variant`) | `currency`, `low`, `mid`, `high`, `market_price`, `trend`, `avg1`, `avg7`, `avg30` | Ver abajo |

**Desglose de `silver.card_prices`:**

- `market` toma los valores `cardmarket` o `tcgplayer`, y `price_date` es el `run_date` de bronze.
- **Cardmarket:**
  - variante `normal`: `low`, `trend`, `avg1`, `avg7`, `avg30`;
  - variante `holo`, solo si algún campo `-holo` no es nulo: `low-holo`, `trend-holo`, `avg1-holo`, `avg7-holo`, `avg30-holo`.
  - En ambas, `currency = 'EUR'` y `mid`, `high` y `market_price` quedan nulos.
  - El campo `avg` de Cardmarket no se guarda, porque `trend` y las medias de 1, 7 y 30 días cubren lo que necesita gold.
- **TCGPlayer:** una fila por cada variante del objeto, es decir, cada clave que no sea `unit` ni `updated`. Se guardan `lowPrice` → `low`, `midPrice` → `mid`, `highPrice` → `high` y `marketPrice` → `market_price`, con `currency = 'USD'`. `trend` y las medias quedan nulas.
- No se crea fila si todos los precios de esa variante son nulos.

`has_price` vale verdadero si la carta tiene al menos una fila en `silver.card_prices` en su última fecha.

### Reglas de la transformación

- Las cartas repetidas en bronze el mismo día (las de varios Pokémon) se quedan **en una sola fila por `card_id`** antes de insertar.
- **Qué días se procesan:** todos los `run_date` de bronze que aún no están en `silver.card_prices`, más siempre el `run_date` actual. Así, si silver no se ejecutó algún día, se pone al día solo. Con `--force`, se reprocesan todos los días de bronze.
- **Precios de un día:** se borran y se vuelven a insertar en una transacción, igual que en bronze. Repetir no duplica.
- `first_seen` es el primer `run_date` en que aparece una carta o colección; `last_seen`, el último.
- Todo el SQL de silver va en una sola transacción: o se aplica entero o no se aplica nada.

### Código

- `etl/src/stages/silver.py` aplica `database/silver.sql` (tablas) y ejecuta las sentencias de transformación con `run_date` como parámetro. Devuelve un resumen con las filas insertadas y actualizadas por tabla, que `etl.py` muestra igual que el de bronze.
- La transformación vive en ficheros SQL dentro de `database/`. El nombre y la división exacta de los ficheros quedan a elección de quien lo programe; ver la nota técnica más abajo.

## Fase 2: gold

### Qué se busca

Gold tiene que servir para lo que hacen hoy el dashboard y el modelo, y también para lo que se les ocurra después, con lo mínimo indispensable. Por eso no hay una tabla por gráfico, sino **tres vistas generales** con el máximo detalle útil y los nombres ya puestos. Cada gráfico nuevo es filtrar, ordenar o agrupar una de ellas.

El enunciado pone dos condiciones: el dashboard lee **solo de gold**, y cada capa se construye **solo a partir de la anterior**. Gold lee únicamente de silver.

### Enfoques considerados

| Enfoque | A favor | En contra |
|---|---|---|
| Una tabla por gráfico (diseño del 9 de diciembre: 5 tablas) | El dashboard no calcula nada | Cada idea nueva obliga a tocar gold |
| Una sola tabla con todo | Un único sitio | Mezcla cartas y días; una carta Tag Team se repetiría y falsearía las sumas |
| **Tres vistas generales** | Cubre lo de hoy y lo que venga; poco código | El dashboard hace filtros y agrupaciones sencillas |

### Vistas y no tablas

Son vistas de PostgreSQL: consultas guardadas con nombre, que se leen igual que una tabla. Siempre están al día con silver, no pueden duplicar datos y añadir una columna es cambiar un fichero. Con unas 1.800 filas por día, la consulta principal tarda unos 40 ms. Si algún día fueran lentas, se pueden convertir en tablas sin cambiar sus nombres.

### `gold.cards`: una fila por carta

Para galerías, buscadores, comparar rarezas, tipos o colecciones, y para el modelo.

`card_id`, `name`, `pokemon` (nombres, text[]), `dex_ids` (integer[]), `set_id`, `set_name`, `category`, `rarity`, `hp`, `types` (text[]), `stage`, `image_url` (completa, acabada en `/high.png`), `has_price`, `first_seen`, `last_seen`, `price_date`, `price_eur`, `price_usd` (las tres, de su último día con precio).

### `gold.price_evolution`: una fila por carta y día

Para cualquier gráfico en el tiempo, las cartas que más suben o bajan, y EE. UU. frente a Europa. El nombre es el que ya espera el dashboard.

- Identificación: `card_id`, `price_date`, `name`, `set_name`, `rarity`, `image_url`.
- Europa (Cardmarket, variante `normal`): `price_eur` (= `trend`, el precio de referencia), `low_eur`, `avg1_eur`, `avg7_eur`, `avg30_eur`.
- EE. UU. (TCGPlayer, la variante con `market_price` más bajo): `price_usd`, `usd_variant`.
- Cambios, en %: `prev_date` y `pct_vs_prev` (frente al día anterior **que haya**, aunque falten días), `pct_vs_avg7`, `pct_vs_avg30`.
- `is_outlier`: verdadero si `price_eur` es más del doble o menos de la mitad de `avg7_eur`. Les pasa a 64 de las 1.792 cartas con precio en euros, y sin este aviso coparían cualquier ranking.

Las cartas con precio en un solo mercado también salen, con el otro vacío.

### `gold.pokemon_value`: una fila por Pokémon y día

Para rankings de Pokémon. Es la única agregación que se deja hecha, porque hacerla a mano es donde es fácil equivocarse: hay cartas con dos Pokémon.

`dex_id`, `pokemon`, `price_date`, `cards_priced`, `total_eur`, `avg_eur`, `median_eur`, `max_eur`, `top_card_id`.

Una carta Tag Team cuenta para cada uno de sus Pokémon, así que **no se puede sumar esta vista entre Pokémon** para sacar un total general; para eso está `price_evolution`.

### Qué sale de cada una

| Idea | Cómo |
|---|---|
| Precio de una carta en el tiempo | `price_evolution` filtrando por `card_id` |
| Las que más suben | `price_evolution` del último día, sin `is_outlier`, con `price_eur >= 1`, ordenada por `pct_vs_avg7` |
| Rareza, tipo o colección más cara | `cards` agrupando por esa columna |
| EE. UU. frente a Europa | `price_evolution`: `price_usd` y `price_eur` |
| Pokémon más valiosos | `pokemon_value` |
| Predecir el precio | `cards`: `price_eur` es el objetivo; no usar `price_usd` como entrada |

### Lo que se deja fuera

- **`set_value`:** solo tenemos cartas de la 4.ª generación, un 10 % de cada colección (mediana). Agrupar `cards` por colección es posible, pero no es el valor de la colección.
- **Tipo de cambio:** se guardan los precios en su moneda original. Sin una API más, bronze no cambia. El dashboard puede aplicar un cambio fijo, indicándolo.
- **Ataques y debilidades:** el modelo de tipos los sigue leyendo de bronze y puede unirlos por `card_id`.

### Código

- `database/gold.sql` borra y vuelve a crear solo estas tres vistas, en una transacción. No toca otros objetos que haya en el esquema `gold`.
- `etl/src/stages/gold.py` aplica el fichero y comprueba que cada vista tiene una sola fila por clave. Si no, falla con un mensaje claro y el ETL se para. Devuelve las filas de cada vista.
- `etl.py` y el `Dockerfile`: las etapas por defecto pasan a ser `bronze,silver,gold`.
- Tests contra `tcg_test`, como en silver.

## Documentación

- El README se actualiza en cada fase: tabla de estado, estructura del proyecto, tablas nuevas y consultas de ejemplo.
- `docs/silver-diagram.html` (y la página publicada): se quita la sección "Por decidir" y el diagrama refleja las columnas de este documento.

## Nota técnica para quien lo programe

psycopg no admite **varias sentencias con parámetros en una sola llamada** a `execute`. Hay dos formas sencillas de pasar `run_date` al SQL:

- separar las sentencias y ejecutarlas una a una;
- fijar el valor en la sesión (`SELECT set_config('etl.run_date', %s, true)`) y leerlo en el SQL con `current_setting('etl.run_date')::date`.

## Lo que queda a criterio de quien lo programe

- Nombres y división de los ficheros SQL de transformación.
- Índices adicionales.
- Cómo se comprueba: sin tests automáticos en el proyecto hoy, como mínimo hay que ejecutar sobre los datos reales y comprobar con consultas los recuentos de arriba:
  - 2.203 cartas;
  - 29 cartas con varias filas en `card_pokemon`;
  - 1.810 con `has_price`;
  - una segunda ejecución sin duplicados.

## Decisiones de diseño tomadas por Claude (revisar)

1. Los nombres de PokéAPI se piden en la etapa **bronze** (tocando código del compañero), porque los datos externos entran siempre por bronze.
2. Se guardan los nombres de **todos** los Pokémon que aparecen en las cartas, no solo los del rango, por las cartas compartidas.
3. En las cartas existentes solo se actualizan `has_price` y `last_seen`.
4. Silver procesa los días de bronze que falten, no solo el de hoy.
5. Gold son vistas, no tablas.
6. `is_outlier` marca las cartas cuyo `trend` difiere más del doble de su media de 7 días; no se borran.
7. En EE. UU. se usa la variante de TCGPlayer más barata, la que más se parece a la versión básica.
8. `pct_vs_prev` compara con el último día que haya, no necesariamente con ayer.
