# MESA — Los acuerdos mueven el mundo. MESA los coordina.

[![ABRIR DEMO MESA](https://img.shields.io/badge/ABRIR%20DEMO-MESA-2457D6?style=for-the-badge)](https://mesa-zeta-six.vercel.app/demo.html) [![COMPROBAR API REAL](https://img.shields.io/badge/COMPROBAR-API%20REAL-20252B?style=for-the-badge)](https://pqau0ioe2g.execute-api.us-east-1.amazonaws.com/v1/health)

**Hackatón México 2026 · Demostración pública**

MESA coordina necesidades, propuestas, autorizaciones y evidencia entre personas, agentes de IA, comercios y sistemas externos. Su Pasaporte de Realidad reconstruye qué fue solicitado, quién autorizó cada paso y qué resultado se pudo observar. Las decisiones permanecen bajo autoridad humana.

### Video de entrega

[Ver el video de MESA en la demo pública](https://mesa-zeta-six.vercel.app/demo.html) · [Archivo MP4 en el repositorio](web/media/MESA_Demo_Hackaton_2026.mp4).

Reconstrucción documental de una solicitud CoDi real y su conciliación mediante Pey. La versión web está optimizada para reproducción; se preservan el contenido y la resolución HD. No constituye una grabación en vivo del pago.

### Prueba MESA

1. [Demo guiada para jueces](https://mesa-zeta-six.vercel.app/demo.html): página pública interactiva conectada a la API real, verificada el 14 de diciembre de 2026.
2. [Aplicación pública](https://mesa-zeta-six.vercel.app/): explora el producto, sus espacios y su cadena de realidad.
3. [Espacio de operaciones](https://mesa-zeta-six.vercel.app/operations.html): requiere cuenta de participante. No se proporcionan credenciales compartidas.
4. [Explorador público de evidencia](https://aptymok.github.io/mesa/web/evidence.html): consulta referencias publicadas con autorización.
5. [Respuesta real de la API](https://pqau0ioe2g.execute-api.us-east-1.amazonaws.com/v1/health): verificación independiente de disponibilidad.

**Alcance de la entrega, 14 de diciembre de 2026:** la interfaz está desplegada en Vercel y el backend AWS fue actualizado mediante el [despliegue exitoso 49468613936](https://github.com/Aptymok/mesa/actions/runs/49468613936). El contrato de disponibilidad de pagos es por cuenta y operación. La [integración #11](https://github.com/Aptymok/mesa/pull/11) incorpora conciliación de cobros personales, recepción de notificaciones y actualización periódica de la interfaz; sus pruebas automatizadas pasaron. Los recibos personales se consultan desde la cuenta de su titular y no se publican sin autorización. Para la demostración, utilizar un cobro existente y mostrar su recibo real de Pey; no generar pagos adicionales ni presentar un registro de consulta directa como verificación de webhook firmado, CEP o compra comercial. El funcionamiento de notificaciones firmadas en producción requiere evidencia independiente. Esta sección sustituye los estados operativos anteriores conservados abajo como historia.

[Documentación operativa](docs/OPERATIONS_RUNTIME.md) · [Código fuente](https://github.com/Aptymok/mesa/tree/main) · [Verificaciones CI](https://github.com/Aptymok/mesa/actions)

---

# MESA — Registro histórico de entrega y operación (12 de diciembre de 2026)

## Estado al 12 de diciembre: backend desplegado; validación externa final pendiente

- Repositorio: `Aptymok/mesa`, rama `main`.
- Último commit anterior a este lote: `4298ea731a8503c82b5d2426161b12e4887aedb4788e02a3ef3349c005a8279c`.
- CI anterior: [run 49043681400](https://github.com/Aptymok/mesa/actions/runs/49043681400), concluido correctamente para ese commit.
- Despliegue AWS: [run 49044775604](https://github.com/Aptymok/mesa/actions/runs/49044775604), concluido correctamente. El registro confirma `MesaStack UPDATE_COMPLETE` en la cuenta AWS `206678448700`, región `us-east-1`.
- API Gateway: `https://pqau0ioe2g.execute-api.us-east-1.amazonaws.com/v1/`.
- Frontend Vercel previamente publicado: [producción](https://mesa-es0nulfkv-jmarin-1113.vercel.app), asociado al commit `4298ea7`.

El despliegue AWS acredita que la infraestructura y el código de ese commit fueron actualizados. **No acredita** que las credenciales externas estén configuradas ni que una tienda, MCP, Pey, un agente con modelo real, un pago o una entrega hayan sido ejercitados.

La ruta `GET /health` está diseñada para informar `status: alive`, `readiness: incomplete` y `production_payments_enabled: false`. Es deliberado: el backend puede estar vivo mientras las operaciones financieras reales siguen deshabilitadas. Este lote incorpora una comprobación automática desde GitHub Actions para comprobar la conectividad del runner con esa API. Esa comprobación no equivale a una prueba desde el navegador o la red local del participante.

### Capacidades implementadas frente a operaciones aún no observadas

El repositorio contiene el ciclo de necesidades y pasaportes, coordinación multiagente, descubrimiento de catálogo, registro de conectores, runtime MCP, gates de autorización, servicios de pago/QR y adaptadores comerciales. La existencia de código y pruebas unitarias no debe presentarse como integración externa validada.

Siguen sin evidencia de operación real: llamada a un proveedor LLM con credenciales productivas; handshake y llamada a un servidor MCP externo; credenciales verificadas de una tienda Shopify o WooCommerce; cuenta Pey verificada y pago real; creación/read-back de un pedido real; fulfillment externo; telemetría de un dispositivo IoT; y validación criptográfica de CEP. No se deben simular ni sustituir con datos ficticios para la entrega del hackatón.

La configuración del navegador en `web/config.js` contiene valores públicos de API Gateway y Cognito como fallback. No son secretos. No se debe afirmar que exista configuración dinámica de Pages por variables del workflow sin verificar el workflow de publicación y sus variables reales.

**Precedencia documental:** el alcance de entrega al inicio del README describe el estado vigente; esta sección histórica y `docs/OPERATIONS_RUNTIME.md` conservan el contexto anterior. El resto del README conserva notas de evolución y decisiones históricas; si una sección antigua contradice este estado, no debe tratarse como estado operativo actual.

---

# Registro técnico e histórico de MESA

## Identidad de producto — Pasaporte de Realidad

MESA es una plataforma para reconstruir verificablemente operaciones ejecutadas por personas, agentes y sistemas externos. No es una pasarela de pagos ni un marketplace. El Pasaporte de Realidad es el núcleo; CoDi, SPEI/CEP, proveedores, MCP e IoT son canales intercambiables de evidencia.

- **Public Home:** `web/index.html` — identidad pública, entrada para participantes y observadores, referencia pública.
- **Operations:** `web/operations.html` — espacio privado para necesidades, ofertas, autorizaciones y conexiones.
- **Reality Passport:** vista privada de reconstrucción dentro de Operations.
- **Public Evidence Explorer:** `web/evidence.html` — consulta pública de recibos selectivamente divulgados.
- **Operational Observatory:** métricas autenticadas calculadas desde registros persistidos; cada indicador declara definición, fuente, periodo, denominador y estado de evidencia.

El contrato de publicación, límites de integridad, niveles de evidencia financiera y capacidades aún no ejercitadas están documentados en `docs/PRODUCT_IDENTITY_AND_EVIDENCE.md`. La implementación del gate de QR está probada como función determinista, pero su invocación automática desde el flujo real de autorización y la aceptación live con Pey siguen pendientes. No se afirma integración Banxico ni validación CEP live.

## Lote final de código pre-AWS — MCP, comercio e IoT

Esta sección registra código y pruebas incorporados después del lote de conexiones. No representa despliegue ni validación con proveedores o dispositivos reales.

### MCP Streamable HTTP
- Cliente MCP implementa `initialize`, `notifications/initialized`, `tools/list` y `tools/call`; acepta respuestas JSON y SSE, negocia versión, persiste el identificador de sesión y aplica timeout, límite de respuesta, rechazo de redirecciones y validación de esquema de argumentos.
- Los permisos se resuelven contra el principal exacto (usuario, comercio o agente), herramienta y scopes declarados. El permiso se comprueba antes de recuperar credenciales o abrir conexión de red.
- Rutas autenticadas: `POST /connectors/mcp/handshake` y `POST /connectors/mcp/call`. Las llamadas de herramienta se registran en la cadena de eventos de la operación mediante el escritor común de Pasaporte.
- El runtime de agentes expone `execute_mcp_tool`; el grant explícito por agente sigue siendo obligatorio.

### Escritura comercial y read-back
- `commerce_writes.py` incorpora adaptadores Shopify GraphQL, WooCommerce REST y webhook HTTPS genérico para crear órdenes y consultar independientemente su estado de cumplimiento.
- `CommerceWriteExecutor` bloquea la escritura salvo pago observado, autorización de comprador activa, consentimiento comercial activo, conexión verificada y scope `orders.create`. Persiste la intención antes del efecto externo, aplica idempotencia y marca el resultado como desconocido ante timeout; no reintenta a ciegas.
- `GuardedCommerceFulfillmentAdapter` conecta los adaptadores con el ciclo existente de `FulfillmentExecutor`.
- No se han utilizado credenciales reales de tiendas ni se ha creado una orden real. Las pruebas de proveedores usan respuestas controladas, no se presentan como observación externa.

### IoT Actuator & Telemetry RETURN
- `iot_connector.py` incluye adaptador webhook HTTPS y simulador determinista. El agente debe ser `fulfillment_executor` o `exception_resolver`; el actuador vuelve a comprobar pago y autorización del comprador.
- La intención idempotente se persiste antes de enviar. La respuesta física debe incluir operación, comando, dispositivo, nonce, timestamp y firma HMAC válida; la telemetría se rechaza si la firma, identidad o ventana temporal no coinciden.
- Se registran `IOT_ACTUATION_DISPATCHED` e `IOT_TELEMETRY_RETURNED`. `passport_events.py` añade eventos a la cadena SHA-256 existente y falla cerrado si no encuentra HEAD.
- Ajustes permite guardar endpoint, token y secreto de firma del puente IoT en Secrets Manager. El modo webhook/MQTT requiere un puente HTTP externo que devuelva telemetría firmada; no hay cliente MQTT nativo. El simulador no es evidencia de dispositivo físico.
- El runtime de agentes expone `dispatch_iot` sólo a Fulfillment y Exception Resolution. La autorización y el pago se revalidan en el actuador.

### Pruebas añadidas
- MCP: handshake, descubrimiento, sesión, denegación por permiso, validación de argumentos y trazabilidad.
- Comercio: bloqueo por falta de consentimiento, escritura idempotente, read-back independiente, timeout sin reintento, contratos Shopify/WooCommerce/genérico.
- IoT: gate de pago/autorización, rol del agente, idempotencia, firma de telemetría y retorno simulado.
- Configuración IoT: prueba de almacenamiento en Secrets Manager sin devolver secretos.
- La suite no demuestra interoperabilidad live, DNS seguro frente a rebinding, operación física, ni aceptación de API de cada tienda. Esos puntos requieren prueba externa posterior.

### Despliegue AWS: cuatro valores públicos de la aplicación
Después del despliegue, copiar exactamente estos cuatro outputs de CDK a variables públicas del workflow GitHub Pages:

1. `MesaApiUrl` → `MESA_API_BASE_URL`
2. `MesaCognitoHostedUiUrl` → `MESA_COGNITO_HOSTED_UI_URL`
3. `MesaUserPoolId` → `MESA_USER_POOL_ID`
4. `MesaUserPoolClientId` → `MESA_USER_POOL_CLIENT_ID`

El nombre de tabla `MesaEventsTableName` es un output operativo adicional para administración y diagnóstico; no es parte de la configuración pública del navegador.

### Secretos fijos previos al primer uso
Crear en AWS Secrets Manager, con los nombres exactos:
- `mesa/pey/api-key`: valor de API key de Pey en texto plano como SecretString.
- `mesa/pey/webhook-secret`: secreto compartido para verificar firma de webhooks Pey.
- `mesa/model-gateway/credentials`: JSON con `endpoint`, `model` y `api_key` para el gateway OpenAI-compatible.

Las credenciales de tienda, cuenta Pey por comerciante, MCP e IoT se guardan después desde Ajustes; son secretos por conexión y no se cargan en el repositorio. Para IoT, el comerciante debe proporcionar `endpoint_url`, `bearer_token` y `device_secret` de al menos 16 caracteres mediante el formulario de Ajustes.


## Actualización del Lote 4

Los cambios siguientes están implementados en `main`. Son capacidades de producto y contratos de integración; no acreditan que AWS, Cognito, Pey o una tienda estén desplegados y verificados en vivo.

- **Propuestas automáticas:** el Pasaporte incorpora una propuesta derivada de observaciones de catálogo persistidas, cantidad/moneda declaradas y autorizaciones/consentimientos vigentes. Prellena oferta, expiración sugerida, idempotencia y campos de cobro compatibles con Pey. Las autorizaciones vencidas o revocadas no se proponen. La propuesta es editable; el agente no confirma ofertas, no autoriza compras ni crea QR.
- **Credenciales de conexiones:** `POST /v1/connectors/credentials` guarda credenciales en AWS Secrets Manager bajo el espacio del comerciante. La respuesta devuelve una referencia segura y el estado, nunca el secreto. `GET /v1/connectors` lista metadatos del dueño; `POST /v1/connectors/revoke` revoca la conexión sin exponer ni borrar el secreto.
- **Verificación:** Pey puede verificarse mediante lectura real de la cuenta bancaria y comparación de titular/estado CoDi. Shopify/WooCommerce pasan a CONNECTED sólo después de una evaluación de catálogo real satisfactoria. MCP queda PENDING: el handshake y la ejecución de herramientas todavía no están implementados.
- **CoDi:** las credenciales Pey guardadas por comerciante se usan para crear QR sólo después de que la cuenta haya sido verificada y no revocada. La autoridad de comprador, el consentimiento del comerciante y el clic explícito de creación siguen siendo gates separados.
- **Pasaporte por agente:** la interfaz muestra identidad, responsabilidad, versión, modelo, snapshots sanitizados de prompt/respuesta, hashes, timestamp, salida y handoffs. La ejecución actual no persiste llamadas reales a herramientas/MCP; la interfaz lo declara como NOT_REPORTED, no lo inventa.
- **Ajustes y manual:** nueva vista de Settings / Connections, selección de permisos mínimos, guardado de credenciales, verificación/revocación y guía contextual de siete pasos para comprador/comerciante.
- **Configuración web:** `web/config.js` ya no se edita manualmente. El workflow de Pages genera `runtime-config.js` desde las variables públicas del repositorio: `MESA_API_BASE_URL`, `MESA_COGNITO_HOSTED_UI_URL`, `MESA_USER_POOL_ID`, `MESA_USER_POOL_CLIENT_ID`. Esos valores se obtienen de los outputs CDK después de un despliegue AWS autorizado. No son secretos; no se han configurado ni desplegado desde esta tarea.
- **Pruebas:** se añadieron pruebas de almacenamiento seguro, revocación, verificación Pey, redacción de secretos, aislamiento del Pasaporte y propuestas sin autoridad ejecutiva. CI sigue ejecutando sintaxis JS, compilación Python, pytest y síntesis CDK.

**Pendientes operativos:** desplegar la pila AWS bajo autorización, configurar variables públicas de Pages, iniciar sesión con cuentas Cognito reales, comprobar tienda y Pey en vivo, provisionar credenciales de MCP y construir/ejercitar handshake y herramientas MCP. No se ejecutó despliegue AWS ni Vercel.

## Actualización del Lote 3

Los siguientes cambios están implementados en `main`; la presencia de código no equivale a una operación comercial observada en vivo.

- **Necesidades conectadas al comercio:** una necesidad de comprador con moneda crea atómicamente su operación vinculada y el inicio de investigación. Las ofertas, autorizaciones, QR, webhooks y pasaporte existentes operan sobre ese mismo identificador.
- **Prioridades:** RED conserva su ventana de diez minutos y monitor programado; ORANGE se marca como expedita; YELLOW como programada. No se inventan duraciones para ORANGE/YELLOW.
- **Coordinación multiagente:** `POST /v1/needs/{needId}/coordinate` usa el runtime existente y persiste la ejecución en la cadena de la necesidad. Consume evidencia del pasaporte comercial vinculado. No inventa proveedores ni ejecuta acciones financieras.
- **Consulta y controles:** `GET /v1/needs` está limitada al dueño autenticado; se conectan cambios de prioridad, registro humano de resultados, finalización con referencia de evidencia y acceso al pasaporte de la operación vinculada.
- **Interfaz web:** formulario de necesidades RED/ORANGE/YELLOW, listado del participante, coordinación, repriorización, pasaporte de necesidad, registro de resultado y referencia de cierre; autenticación Cognito Hosted UI con Authorization Code + PKCE; registro de tienda, evaluación de catálogo, confirmación de oferta, autorización del comprador, consentimiento de cuenta de pago, creación de QR autorizado, carga de evidencia y confirmación de entrega.
- **Sesión web/API:** CDK configura el grant OAuth de Cognito, Hosted UI domain, callback/logout allowlist y CORS para los orígenes actuales de Pages y Vercel. Los valores de API Gateway, User Pool y App Client deben copiarse de los outputs tras un despliegue AWS autorizado; no se han inventado ni provisionado aquí.
- **Límites de ejecución:** la interfaz no contiene credenciales. `web/config.js` requiere URL real de API Gateway y parámetros públicos de Cognito. El gateway LLM requiere Secrets Manager. Los adaptadores Shopify/WooCommerce siguen siendo de lectura; no hay ejecución real de pedidos ni adaptador de fulfillment de producción.
- **Validación:** CI ejecuta pytest, compilación, sintaxis JavaScript y síntesis CDK. Cada resultado se atribuye al SHA exacto en GitHub Actions.
- **Publicación:** no se ejecutó despliegue AWS ni Vercel. Los cambios de código se realizaron en `main`; no se modificó configuración Vercel.

La cadena comercial completa permanece **pendiente de validación empírica**: configuración de API/Cognito, despliegue AWS autorizado, credenciales LLM y tiendas, Pey en vivo, servidor MCP verificado y cumplimiento de proveedor con evidencia independiente.

## Actualización del Lote 2

Esta actualización prevalece sobre las secciones históricas inferiores. La implementación nueva está en `main`; la presencia de código no acredita una integración comercial en vivo.

- **Motor de estados:** implementada la secuencia REQUESTED → IN_RESEARCH → OFFERED → AUTHORIZED → IN_EXECUTION → PAID → IN_FULFILLMENT → COMPLETED. Las transiciones actualizan estado, evento y HEAD de la cadena en una transacción DynamoDB; las guardas verifican identidad, autorización, pago observado y evidencia de cumplimiento.
- **Runtime multiagente:** doce agentes registrados; gateway de modelos desacoplado; contexto, prompts, evaluación, handoffs, reintentos acotados y persistencia de prompts/respuestas/modelo/versiones en el Pasaporte. El endpoint autenticado existe. **La llamada real al proveedor sigue pendiente** de provisionar `mesa/model-gateway/credentials` en Secrets Manager.
- **HUB de conectores:** descubrimiento de URL con validación HTTPS y rechazo de destinos locales/privados; registro MCP con consentimiento y permisos declarados. El registro queda PENDING_VERIFICATION. **No se ha ejecutado handshake MCP, descubrimiento real de herramientas ni ejecución de herramientas.**
- **Bóveda de evidencia:** endpoints autenticados, bucket S3 privado y versionado, Object Lock governance con retención predeterminada de 365 días, metadatos y SHA-256; el Pasaporte reconstruye evidencias, agentes y fulfillment. Integridad del archivo no equivale a verdad del contenido.
- **Fulfillment:** executor con autorización persistida, pago/QR exacto, clave de idempotencia, reconciliación de resultados desconocidos y confirmación independiente del comprador. **Falta un adaptador real de ejecución de pedidos para Shopify/WooCommerce y sus credenciales.**
- **Límite operativo:** no hay despliegue AWS observado, pago CoDi real ejecutado por MESA, llamada LLM de producción, servidor MCP conectado ni fulfillment comercial observado. Los contratos y pruebas no sustituyen esos ejercicios.
- **Documentación detallada:** [docs/OPERATIONS_RUNTIME.md](docs/OPERATIONS_RUNTIME.md).

La CI de GitHub ejecuta pruebas Python y síntesis CDK. El último resultado debe leerse por SHA exacto en Actions; no se declara éxito por el mero hecho de que el run haya comenzado.

**Nota de publicación:** aunque el workflow personalizado de Pages quedó manual, se han observado ejecuciones nativas llamadas `pages build and deployment` disparadas por pushes a `main`. Por tanto, la configuración de Pages del repositorio puede publicar automáticamente. No he ejecutado un despliegue AWS ni Vercel; no afirmo que Pages haya permanecido sin publicar.


Esta sección prevalece sobre las notas históricas de verificación que aparecen más abajo. El estado se limita a lo observado en el repositorio y GitHub Actions; código presente no equivale a integración desplegada.

- **Código y CI:** el commit `44800c00de6fbed509d92d1c31dcc3fe4b92940d012ceae80895d8e8b8d6228e` tiene ejecuciones exitosas de `MESA Python CI` (run `48292113946`) y `Publish MESA web` (run `48292113948`). La ejecución de publicación confirma que Pages publicó; no valida que la interfaz esté conectada a una API.
- **Base funcional presente en código:** registro de eventos encadenados en DynamoDB, reconstrucción del pasaporte, contratos y autorizaciones deterministas, creación de QR con Pey, recepción/verificación de webhook y lectura de transacción, adaptadores de catálogo Shopify/WooCommerce de solo lectura, y endpoint Cognito autenticado para que un comerciante ejecute la evaluación de catálogo reutilizando el flujo determinista existente. El endpoint carga credenciales desde Secrets Manager bajo el espacio de nombres del comerciante y registra ejecuciones, handoffs y observaciones en la cadena de evidencia. También existen necesidades RED/ORANGE/YELLOW y definición CDK/Cognito.
- **No observado como operación real:** despliegue de la pila AWS, Cognito activo para usuarios finales, credenciales de una tienda conectada, catálogo real consultado desde una cuenta de comerciante, pago CoDi real ejecutado por MESA, webhook de producción, cumplimiento verificado por el proveedor, runtime multiagente con LLM/MCP, ni reconstrucción histórica demostrada a seis meses.
- **Agentes:** el flujo de catálogo existente ejecuta roles deterministas de Python; no debe describirse como un sistema de doce agentes LLM. No hay autorización financiera delegada a modelos.
- **Publicación web:** desde el commit que incorpora este estado, GitHub Pages queda disponible únicamente mediante ejecución manual de `workflow_dispatch`. Los cambios internos en `main` ya no deben publicar automáticamente la web. La CI de código permanece separada de la decisión de publicar.
- **Vercel:** el frontend estático que se desplegó manualmente en una cuenta nueva no acredita backend operativo; su configuración de API no está conectada a una API AWS desplegada.

La cadena comercial completa sigue **sin cierre empírico**. Los siguientes gates externos son: cuenta y permisos AWS para desplegar CDK; secretos Pey de producción y habilitación comercial; credenciales OAuth/API y consentimiento de un comerciante real; y evidencia de una operación completa con cumplimiento independiente. Las tareas de código y pruebas que no dependan de esos recursos pueden avanzar sin declarar esos gates satisfechos.

---


**Los acuerdos mueven el mundo. MESA los coordina.**

MESA is an independent, multi-agent coordination platform for real economic operations between people and small businesses. It coordinates requests, offers, explicit human authorization, CoDi payments, fulfillment, and an auditable Operation Passport.

MESA is not a marketplace that takes custody of money. Each merchant remains the payee for its own transactions. MESA does not aggregate, hold, split, route, or redistribute funds.

## Hackatón México 2026

MESA is being built to compete for:
- The general Hackatón México award.
- The Pey Shopify Bounty.
- The Pey WordPress Bounty.

The Shopify and WooCommerce integrations must be separate, independently demonstrable bounty deliverables. They must not be treated as one interchangeable connector.

## Required bounty technology

The published Pey bounty requirements specify:
- **AWS CDK**: the project infrastructure must be deployed with CDK.
- **AWS Lambda + API Gateway**: API functions must be written in **Python**.
- **Amazon DynamoDB**: required when the application persists data.
- **Pey CoDi API**: create payment messages, receive signed webhooks, and verify transaction outcomes.

The published requirements do **not** prescribe a particular multi-agent framework or LLM provider. MESA will implement a genuine multi-agent architecture in Python, within the required AWS deployment model. The model/provider choice remains an explicit implementation decision, not an assumed sponsor requirement.

## Multi-agent system

The planned agent roles are:
1. **Coordinator Agent** — decomposes an operation into bounded tasks and tracks dependencies.
2. **Request Agent** — structures the buyer's request and clarifies missing information.
3. **Supplier Agent** — obtains current offers and availability from participating merchants; cannot accept an order or reserve inventory without merchant authority.
4. **Offer Evaluation Agent** — compares valid offers and explains trade-offs using sourced facts.
5. **Authorization Gate** — a deterministic policy boundary requiring explicit human approval before a charge or binding commitment.
6. **Payment Agent** — creates the Pey CoDi payment message only after authorization and validates payment events.
7. **Fulfillment Agent** — releases only the fulfillment action permitted by a verified payment and merchant policy.
8. **Evidence Agent** — assembles the append-only operation history and Operation Passport.
9. **Shopify Adapter Agent** — a separately packaged Shopify integration.
10. **WooCommerce Adapter Agent** — a separately packaged WordPress/WooCommerce integration.

Agents may propose, retrieve, classify, and coordinate. They may not fabricate facts, grant themselves authority, authorize payments, or silently convert uncertainty into confirmation. High-impact actions are enforced by deterministic application policy, not by an LLM's assertion.

## Product flow

Request → real offer → explicit authorization → Pey CoDi charge → signed webhook → transaction read-back → bounded fulfillment action → Operation Passport.

## Project status

This repository is the independent MESA product repository. Implementation status must be reported from committed code and exercised tests. A plan, mock, sandbox-only payment, or generated demo data is not evidence of a production payment flow.

## Working principles

- Real participants and real merchant authorization.
- No fake offers, payment events, inventory, or fulfillment.
- Idempotent handling of webhook retries and distinct transaction IDs.
- Explicit separation of observed, declared, derived, inferred, simulated, and missing information.
- Shopify and WooCommerce bounty deliverables remain separable from the MESA core.
- Keep SFI institutional systems and data isolated; MESA is its own product and runtime.


## Implemented code (5 December 2026)

The following implementation is committed on `main`:

- Typed operation, actor, offer, authorization, event, and payment-observation contracts.
- Deterministic authorization bound to the buyer, operation, offer, merchant, amount, currency, and validity window.
- Canonical event hashing and atomic append to DynamoDB.
- Standard Webhooks v1 signature and timestamp verification over original API Gateway request bytes.
- Pey client for `GET /bank-account/:id`, `POST /codi/qr`, and `GET /transaction/:id`.
- Merchant account preflight: the Pey account must be ACTIVE and its registered holder name must match the legal name declared in the merchant-owner consent record. This is a name match, not independent legal KYC.
- Append-only buyer payment authorization and merchant-account consent records, each with a separate revocation record.
- Durable QR-creation intent before the provider POST. The reservation transaction rechecks both buyer authorization and merchant consent, including absence of revocation, before the external call. A timeout is marked `CREATION_UNKNOWN`; the POST is never blindly retried.
- QR webhook normalization against Pey transaction read-back, including transaction ID, QR ID, merchant bank-account ID, amount, PAID status, CODI method, payable type, currency, and payment timestamp.
- DynamoDB payment classification: the first valid transaction can make fulfillment `RELEASE_READY`; a second distinct transaction is recorded as overpayment without releasing fulfillment again; a repeated transaction ID is acknowledged as a duplicate after durable read-back.
- `POST /webhooks/pey` Lambda route: signed events are verified, read back, classified, and receipted before 2xx. Completed webhook IDs are checked before repeating provider calls; transient failures return 5xx for provider retry.
- Cognito JWT actor resolver with default buyer role and admin-assigned merchant-owner group plus a merchant binding that the public app client cannot write. `GET /operations/{operationId}/passport` checks that the authenticated buyer or merchant owner is recorded on the operation.
- Operation Passport reconstruction library reads the durable operation partition, validates the event hash chain against its stored head, reconstructs buyer and merchant consent/revocation records, and reports missing or contradicted evidence without filling gaps.
- AWS CDK definition for API Gateway, Python Lambda, retained DynamoDB evidence table, Cognito participant user pool/client with buyer and merchant-owner groups, authenticated Passport route, and Secrets Manager access for Pey credentials.
- GitHub Actions workflow for Python tests and CDK synthesis.

**Still not implemented or operationally exercised:** a merchant-facing endpoint that invokes the live catalog workflow using merchant-managed Shopify/WooCommerce credentials; merchant integration onboarding and credential lifecycle; LLM-backed agent reasoning and tool selection; deployed participant authentication, administrator role-assignment workflow, and account-recovery exercise; independent proof of legal account ownership; Shopify app installation/OAuth and merchant-facing installation flow; a separate WordPress plugin deliverable or other brief-specific WordPress integration; fulfillment worker that executes and verifies the merchant's actual action; a usable web/mobile user interface; and production deployment. The new offer, authorization, consent, revocation, and QR endpoints are backend code paths; they are not yet a complete user-facing application. No live merchant catalog has been connected and no real CoDi payment has been performed by MESA.


## Local verification

On Windows PowerShell, run:

```powershell
.\scripts\verify.ps1
```

On macOS/Linux, run:

```bash
bash scripts/verify.sh
```

These commands install the Python test and CDK dependencies, run pytest, and synthesize the CDK application locally. They do not deploy AWS resources or create CoDi charges.

## Verification status

The observed GitHub Actions checkout failure was caused by a Git object-format mismatch: the repository exposes 64-character SHA-256 object IDs, while actions/checkout initialized a SHA-1 repository (`fatal: mismatched algorithms: client sha1; server sha256`). The workflow now downloads the public source archive.

**Observed CI run:** all 54 Python tests passed (`54 passed in 0.11s`). CDK synthesis then failed because the API Gateway method was passed an unsupported `method_options` keyword. That call was corrected to `options`, and the deprecated DynamoDB point-in-time recovery property was replaced with the current specification object in commit `f6a9619`. A rerun against that fix has not yet been observed. Therefore Python tests are validated on the preceding commit; CDK synthesis remains unverified, and no AWS deployment has occurred.


## Connected commercial API routes (backend code)

The following Cognito-protected routes are now present in the API and CDK stack:

- `POST /operations`: buyer creates a declared request.
- `POST /operations/{operationId}/offers`: authenticated merchant owner records a confirmed offer only when its source reference exists in a valid persisted catalog-observation event chain. The offer is idempotent by merchant-supplied idempotency key.
- `POST /operations/{operationId}/offers/{offerId}/authorizations`: the buyer authorizes the exact persisted offer amount, currency, merchant, and validity window.
- `POST /merchants/{merchantId}/payment-account-consents`: merchant owner records explicit authorization for the destination bank account.
- `POST /operations/{operationId}/payment-qr`: merchant owner initiates QR creation using the persisted buyer authorization and merchant account consent. The workflow performs the Pey bank-account read-back and retains its no-blind-retry behavior.
- `POST /operations/{operationId}/authorizations/{authorizationId}/revocations`: buyer revokes a persisted payment authorization.
- `POST /merchants/{merchantId}/payment-account-consents/{consentId}/revocations`: merchant owner revokes destination-account consent.
- `GET /operations/{operationId}/passport`: buyer or a merchant owner with a confirmed offer can read the reconstructed evidence record.

Offer creation, its event-chain append, and its durable offer record are committed in one DynamoDB transaction. The buyer authorization and merchant account consent remain separate, revocable authority records. The QR route is not a payment confirmation: only the signed Pey webhook plus provider transaction read-back can establish the payment result.

**Important integration boundary:** there is not yet an API route or user interface that configures a merchant connector and invokes the catalog workflow. The catalog workflow is currently callable as Python code and requires real merchant credentials. Therefore the routes above do not yet form a user-operable end-to-end app.

## Commerce adapters

Two independent, read-only catalog connectors now exist:

- **Shopify:** Admin GraphQL API version `2026-10`; reads product variants, prices, product status, aggregate sellable quantity, availability, tracked/untracked state, and up to 20 per-location available quantities per variant (larger location sets are rejected rather than silently truncated). Query pages are capped at 10 variants to bound GraphQL cost. Requires `read_products` and `read_inventory` scopes plus a merchant-issued Admin API token.
- **WooCommerce:** REST API `wc/v3`; reads the store currency, published simple/external/grouped products, and published variations for variable products. Uses HTTPS Basic Authentication with a read-only consumer key/secret and follows the documented `X-WP-TotalPages` pagination headers.

Both adapters normalize into a provider-neutral catalog observation contract, preserve unknown stock as null, retain source identifiers and observation timestamps, and do not reserve, update, or otherwise mutate merchant inventory. They are connector libraries, not complete sponsor-bounty submissions: Shopify app installation/OAuth, a WordPress plugin or other deliverable required by the official WordPress brief, merchant-facing authorization screens, webhooks, live store credentials, and end-to-end merchant tests remain outstanding. The WooCommerce REST adapter is not itself a WordPress plugin. No merchant store credentials have been connected, so no real catalog has yet been observed.

Official references:
- Shopify Admin GraphQL: https://shopify.dev/docs/api/admin-graphql/2026-10/queries/productVariants
- Shopify inventory levels: https://shopify.dev/docs/api/admin-graphql/2026-10/objects/InventoryLevel
- WooCommerce REST API v3: https://woocommerce.github.io/woocommerce-rest-api-docs/


## Multi-agent catalog workflow

The first executable role chain is implemented in `src/mesa/catalog_workflow.py`:

1. `RequestAgent` validates the buyer's declared item, quantity, currency, and optional unit-price limit.
2. `SupplierAgent` performs a real read-only catalog request through the Shopify or WooCommerce adapter.
3. `OfferEvaluationAgent` compares provider observations with the request while preserving unknown inventory and provider availability signals.
4. `CoordinatorAgent` selects a candidate only for the next human decision: merchant confirmation.

Each execution and handoff is appended to the operation's hash-linked DynamoDB event chain as it occurs. The normalized catalog observations that influenced the decision are also persisted (up to 25 matching items, including the selected candidate; truncation is explicit). Supplier failures are also recorded. A sufficient catalog quantity is not treated as a reservation or accepted offer; unknown stock and shortfalls remain explicit review states.

These role agents are deterministic Python components today. **No LLM provider is connected yet, and this workflow has not been operationally exercised against a live merchant store.** It is implemented code, not a claim that a model-driven autonomous agent system or full commerce transaction is complete.

## AWS infrastructure baseline

The CDK stack defines API Gateway routes `GET /health`, `POST /webhooks/pey`, Cognito-protected `POST /operations`, and Cognito-protected `GET /operations/{operationId}/passport`; a Python 3.12 Lambda; a retained DynamoDB operation-event table with point-in-time recovery; and a Cognito user pool/client with buyer and admin-assigned merchant-owner groups. It imports two Secrets Manager values by name: `mesa/pey/api-key` and `mesa/pey/webhook-secret`. The stack has not been synthesized or deployed to an AWS account.


## Pey integration references

- CoDi API: https://docs.pey.mx/docs/api/codi-api/
- CoDi QR payment webhook: https://docs.pey.mx/docs/webhooks/codi/qr/
- Transaction read-back: https://docs.pey.mx/docs/api/get-transaction/

The current implementation and verification state is recorded in this README and in the code. The CI workflow was updated to download the repository source archive because the runner's Git checkout failed on the repository's SHA-256 object format. No passing CI run or successful CDK synthesis has yet been observed.


## Latest CI observation — 5 December 2026

GitHub Actions run 140 (`47567575662`) for commit `11b461aba7b1cfee5ecc41e660a2f6278f86509eef5d5bf6985f2e96226e9a02` completed successfully. The workflow's test step and AWS CDK synthesis step both completed with success. This verifies the repository's current test suite and infrastructure synthesis for that commit; it does not mean the stack has been deployed or exercised in AWS.


## Latest CI observation — 5 December 2026 (Passport correction)

GitHub Actions run 145 (`47570656335`) for commit `fab9ed07a57b3413de2695219e91756a12d7743a90554375ad066ded8067bd98` completed successfully. Both the Python test step and AWS CDK synthesis step report success. The run includes the Passport regression test for reconstruction of the buyer-declared request. This is CI/synthesis evidence only; no AWS deployment or live runtime exercise is implied.

## Latest verification — 5 December 2026

GitHub Actions run 167 (47578215610) for commit 374d2d1c7b2d99fb2cbc9717f211c14eccbecfa53854b71fe7c2029f0e441fd4 completed successfully: 65 Python tests passed in 0.16 seconds and AWS CDK synthesis succeeded. This is source/test/synthesis verification only. The new merchant-offer and commercial API paths do not yet have dedicated end-to-end route tests, and no AWS deployment, live merchant catalog, real QR payment, webhook round-trip, or fulfillment action has been observed.



## Human-governed business needs — 5 December 2026

The following need-management backend paths are now committed on `main`:

- `POST /needs`: an authenticated buyer or merchant owner creates a business need with a human-selected criticality (`RED`, `ORANGE`, or `YELLOW`), quantity, unit, and optional target time.
- `PATCH /needs/{needId}/criticality`: only the authenticated human who created the need may change its criticality. Agents cannot call this service as an actor; `GREEN` is rejected as a priority because it represents completion, not urgency.
- `POST /needs/{needId}/completion`: the human owner can declare completion and attach an evidence reference. The completion event is retained in the need's hash-linked event history.

Each need is stored in the existing DynamoDB evidence table under its own partition. Creation and state transitions use conditional DynamoDB transactions and append-only hash-linked events. The service records a completion evidence reference, but the current endpoint does not independently validate that reference against a merchant fulfillment system. Therefore the green/completed state is currently a human declaration with a supplied evidence reference, not independently verified fulfillment.

**Not yet implemented:** the automated RED catalog-discovery worker (the deadline monitor is implemented in CDK but not deployed); delivery and courier time/cost estimation; ORANGE/YELLOW scheduling; connected-store credential onboarding; catalog prospect discovery and invitation flow; cross-store product aggregation; catalog refresh/price-history lifecycle; write-capable Shopify/WooCommerce operations such as stock reservation or decrement; and the web interface. Existing commerce adapters remain read-only. No real store or supplier has been connected.


Need criticality tests were added in `tests/test_needs.py` for human-only creation, rejection of agent actors, rejection of GREEN as a priority, owner-only reprioritization, and conditional evidence-chain updates. The need-management regression tests, including RED deadline handling and human-only criticality changes, are included in the successful CI run 220 described below.


### RED search timing — 6 December 2026

A RED need now starts a ten-minute search measurement window at creation. The persisted need record includes the start time, deadline, and an in-progress state. A human owner can submit one search outcome (`FOUND`, `NOT_FOUND`, or `BLOCKED`) with an evidence reference through `POST /needs/{needId}/search-result`. MESA calculates elapsed seconds and records whether the result was within the ten-minute RED window or breached it. The result, timing, evidence reference, and event hash are appended atomically to the need's evidence chain. A human reprioritization restarts the measurement window; a new ten-minute deadline applies only when the selected criticality is RED.

**Automated deadline detection:** the CDK stack now defines a sparse DynamoDB index for active RED deadlines and a dedicated Lambda invoked by EventBridge once per minute. The monitor queries only due RED needs, conditionally marks each as `EXPIRED` / `BREACHED`, and appends a `DERIVED` deadline-expiry event to the existing hash chain. Conditional transactions prevent a stale scheduled read from overwriting a human-submitted result or a human reprioritization. A human may still submit the actual search outcome after expiry; MESA records it as late. Non-RED needs are excluded from the deadline index.

**Operational boundary:** this is implemented code and CDK synthesis scope, not a deployed AWS service. The scheduler has not yet run against a live DynamoDB table. It records expiry; it does not yet send a user notification, perform the catalog search, or reserve inventory. The search-result endpoint still accepts a human-attested result and evidence reference. Shopify/WooCommerce catalog connectors remain separate read-only capabilities and are not yet wired to needs. ORANGE/YELLOW scheduling and courier/delivery estimation remain open.


## Dual-role participant accounts

A single Cognito participant may hold both the buyer and merchant-owner roles, bound to the merchant organization assigned by an administrator. Endpoint authorization checks the required role independently; a role on the account does not grant the other role's permissions to an action. When a dual-role participant creates a need, the request must explicitly identify whether they are acting as a buyer or as the merchant owner. New accounts without an assigned merchant-owner role retain the default buyer capability.

The role resolver and API checks have been updated for this model. Regression coverage was updated for the dual-role identity; a completed CI run containing all latest role changes is still pending.


### Need purchase constraints — 6 December 2026

Human need declarations now optionally retain a three-letter currency code and a maximum unit-price ceiling. If a ceiling is supplied, currency is mandatory and the ceiling must be a finite positive decimal string. Both values are written into the initial need state and the hash-linked `NEED_CREATED` event in the same DynamoDB transaction. A need may also declare currency without a price ceiling.

These fields are buyer-declared constraints, not a provider price observation, budget approval, merchant offer, or purchase authorization. They do not change the human-only criticality rule and do not initiate a catalog query. They establish the minimum structured purchasing context needed for the next integration step. No currency conversion or delivery/urgency/courier cost is inferred.


The authenticated `POST /needs` endpoint accepts the optional fields `currency` and `maximum_unit_price`. Example buyer-declared request body:

```json
{
  "description": "Falta jamón",
  "quantity": 15,
  "unit": "kg",
  "criticality": "RED",
  "currency": "MXN",
  "maximum_unit_price": "125.50"
}
```

The price ceiling must be sent as a decimal string to avoid binary floating-point rounding. These optional constraints are persisted with the need declaration; the endpoint does not query stores or authorize spending.


## Latest CI observation — 6 December 2026 (Need purchase constraints)

GitHub Actions run 220 (`47631016028`) for commit `2957c2bf5404f321f2c87430ae68e94d19759d42fad44c0eb1501e55cce1c927` completed successfully. All 91 Python tests passed in 0.10 seconds, and AWS CDK synthesis succeeded. The run includes the optional need currency and unit-price ceiling fields, validation against invalid or floating-point price input, and existing deadline-monitor regression coverage. This verifies code, tests, and infrastructure synthesis only; AWS resources remain undeployed, and no live merchant catalog search has been exercised.


## Merchant catalog assessment API

The authenticated merchant-owner endpoint `POST /v1/operations/{operationId}/catalog-assessments` reuses the existing deterministic catalog workflow. It reads the buyer request from the persisted operation, requires a valid event chain, and loads the store connection from AWS Secrets Manager using the merchant identity assigned in Cognito.

Provision one secret out of band for each verified merchant:

- Secret name: `mesa/merchants/<merchant_id>/store-connection`
- Shopify SecretString JSON: `{"provider":"shopify","shop_domain":"<shop>.myshopify.com","access_token":"<admin-api-token>"}`
- WooCommerce SecretString JSON: `{"provider":"woocommerce","store_url":"https://<store-host>","consumer_key":"<consumer-key>","consumer_secret":"<consumer-secret>"}`

Do not commit store credentials, put them in browser requests, or expose them in logs. The Lambda role is scoped to read secrets under the `mesa/merchants/*` namespace. Cognito merchant-owner group membership and merchant ID must be assigned administratively; email verification alone is not merchant verification.

This endpoint performs read-only catalog assessment and persists its observations, agent executions, and handoffs in the operation evidence chain. It does **not** create a merchant offer, reserve stock, authorize payment, create a QR, or execute fulfillment. The merchant must separately confirm an offer through the existing offer endpoint. A catalog assessment is not proof of current inventory at fulfillment time.
