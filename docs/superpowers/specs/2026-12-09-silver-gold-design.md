# Diseño de las capas silver y gold

Fecha: 9 de diciembre de 2026 · Estado: pendiente de aprobación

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
| Tablas de gold | `card_price_history`, `top_movers`, `pokemon_value`, `set_value`, `usd_vs_eur` |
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

### Nueva fuente: tipo de cambio

- **`bronze.raw_exchange_rates`** (`rate_date` PK, `fetched_at`, `payload` JSONB). Guarda la respuesta de Frankfurter (`https://api.frankfurter.app/<fecha>?from=EUR&to=USD`), una API gratuita sin clave que publica los tipos de cambio del Banco Central Europeo. Se pide en la etapa bronze, un día por ejecución, junto con los que falten.
- **`silver.exchange_rates`** (`rate_date` PK, `eur_usd`).
- El BCE no publica en fines de semana ni festivos. Para esos días se usa el último tipo publicado anterior a la fecha.

### Tablas (fichero `database/gold.sql`)

Las tablas de gold **se reconstruyen enteras en cada ejecución**. Hoy son pequeñas (unas 2.000 filas por día), y así se evitan inconsistencias.

**Precio de referencia de una carta en un día:** el `trend` de Cardmarket de la variante `normal`. Si no existe, el de la variante `holo`. Las cartas sin Cardmarket no tienen precio de referencia y no aparecen en gold, salvo en `usd_vs_eur`, donde tampoco pueden compararse y se excluyen.

| Tabla | Una fila por | Columnas principales |
|---|---|---|
| `gold.card_price_history` | carta y día | `card_id`, `price_date`, `name`, `set_id`, `ref_variant`, `trend_eur`, `avg1`, `avg7`, `avg30`, `change_1d` y `pct_1d` (respecto a la foto anterior; nulos si no la hay), `pct_vs_avg7` y `pct_vs_avg30` (trend frente a las medias de Cardmarket, disponibles desde el primer día) |
| `gold.top_movers` | carta y ventana (`7d`, `30d`) en la última fecha | `card_id`, `name`, `window`, `trend_eur`, `pct_change`, `direction` (`up`/`down`), `rank` (1 = el que más se mueve en esa dirección). Basado en `pct_vs_avg7` y `pct_vs_avg30`. Solo cartas con `trend_eur ≥ 1 €`, para que las cartas de céntimos no dominen la tabla |
| `gold.pokemon_value` | Pokémon y día | `dex_id`, `name`, `cards_priced`, `total_trend_eur`, `avg_trend_eur`, `max_trend_eur`, `top_card_id`. Una carta Tag Team cuenta para cada uno de sus Pokémon |
| `gold.set_value` | colección y día | `set_id`, `name`, `cards_priced`, `total_trend_eur`, `avg_trend_eur`, `max_trend_eur`, `top_card_id` |
| `gold.usd_vs_eur` | carta y día | `card_id`, `price_date`, `trend_eur`, `tcg_variant`, `market_usd`, `eur_usd`, `market_usd_in_eur`, `diff_pct`, `cheaper_in` (`EU`/`US`). La variante de TCGPlayer elegida es la de `market_price` más bajo, la que más se parece a la versión básica |

### Código

- `etl/src/stages/gold.py` aplica `database/gold.sql` en una transacción y devuelve las filas por tabla.
- `etl.py`: cuando gold esté hecho, las etapas por defecto pasan a ser `bronze,silver,gold`. Mientras solo exista silver, `bronze,silver`.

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

1. Los nombres de PokéAPI y el tipo de cambio se piden en la etapa **bronze** (tocando código del compañero), porque los datos externos entran siempre por bronze.
2. Se guardan los nombres de **todos** los Pokémon que aparecen en las cartas, no solo los del rango, por las cartas compartidas.
3. En las cartas existentes solo se actualizan `has_price` y `last_seen`.
4. Silver procesa los días de bronze que falten, no solo el de hoy.
5. Si no hay variante `normal` en Cardmarket, el precio de referencia es el `trend` de la variante holo.
6. `top_movers` filtra cartas por debajo de 1 € y usa las medias de Cardmarket.
7. Gold se reconstruye entero en cada ejecución.
8. Tipo de cambio diario del BCE (vía Frankfurter) en lugar de uno fijo, porque uno fijo falsearía la comparación con el tiempo.
9. En `usd_vs_eur`, la variante de TCGPlayer es la de precio más bajo.
