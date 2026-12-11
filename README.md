# ServiTech — MVP en AWS

ServiTech permite registrar y consultar servicios técnicos. Terraform administra
la infraestructura del MVP. La demostración requiere un INSERT real en PostgreSQL
y un SELECT del mismo registro por el ID devuelto; una respuesta simulada no basta.

## Guía rápida: desplegar desde GitHub Actions

Un push o merge a `development` o `main` ejecuta `ServiTech CI`: construye los paquetes y valida el proyecto, pero **no modifica los recursos de AWS**. El despliegue de infraestructura se inicia manualmente y siempre sigue el flujo `plan` → revisión → `apply`. Los siete paquetes Lambda se construyen dentro del workflow; no es necesario subir ZIP manualmente.

### Desplegar DEV

1. Confirma que los cambios ya están en la rama `development` y que `ServiTech CI` terminó correctamente.
2. En GitHub, abre **Actions** → **ServiTech Deploy DEV/PROD** → **Run workflow**.
3. Selecciona la rama `development`, el ambiente `dev` y la operación `plan`. Ejecuta el workflow.
4. Cuando termine, revisa el resumen. Registra exactamente el **Commit** y la **Huella del plan privado**. Revisa también los valores completos del plan por el canal administrativo privado descrito más abajo; el resumen de Actions solo muestra tipos, nombres estáticos y acciones.
5. Solo después de aprobar el plan, vuelve a ejecutar el mismo workflow sobre la misma rama y el mismo commit. Selecciona `dev` y `apply`, y completa `reviewed_commit` y `reviewed_digest` con el SHA y la huella del plan revisado.
6. Si GitHub solicita aprobación del Environment `dev`, aprueba únicamente después de revisar el plan. El workflow vuelve a generar el plan y aplica solo si coincide con la huella aprobada. Si cambia, se detiene: hay que generar y revisar un plan nuevo.
7. Tras un `apply` exitoso, verifica los recursos en AWS y ejecuta las pruebas funcionales reales del servicio.

### Desplegar PROD

Repite el mismo procedimiento usando la rama `main` y el ambiente `prod`. PROD requiere que DEV haya sido validado, que exista el ajuste regional de logs compartido obtenido desde DEV y que se cumplan las aprobaciones del Environment `prod`. No uses `development` para desplegar PROD ni `main` para desplegar DEV.

### Antes de ejecutar el workflow

- Deben existir los GitHub Environments `dev-plan`, `dev`, `prod-plan` y `prod`, con las variables y secretos documentados en **Ambientes y despliegue manual**.
- Deben estar configurados los cuatro roles OIDC de IAM, cada uno limitado a su Environment y operación.
- Deben haberse inventariado y respaldado los estados S3 existentes y confirmado el workspace correcto. No inicies un estado vacío sobre recursos existentes ni migres el estado automáticamente.
- Deben existir los secretos de aplicación y la configuración Terraform de cada ambiente.
- Solo después de completar la preparación administrativa y verificar los estados se debe establecer `DEPLOYMENT_READY=true`. No lo actives para saltarte una validación.
- Las migraciones SQL, la carga de usuarios/sedes/asignaciones y las pruebas reales indicadas en este README son tareas administrativas separadas; el workflow de Terraform no las ejecuta.

Si el paso **Comprobar rama, revisión y preparación administrativa** falla, revisa primero el Environment seleccionado, sus variables/secretos, el rol OIDC, el bucket/estado y `DEPLOYMENT_READY`. El fallo no demuestra por sí solo que falte código Terraform. No ejecutes `terraform apply` manualmente como atajo.

### Retirada de DEV

`destroy-dev.yml` es deliberadamente un workflow informativo: **no ejecuta `terraform destroy` ni modifica AWS**. RDS y Cognito conservan protecciones contra destrucción y DEV mantiene recursos/ajustes regionales compartidos con PROD. La retirada requiere un procedimiento separado, inventario y respaldo de datos, restauración verificada, revisión de dependencias compartidas y autorización expresa. No retires las protecciones ni borres recursos para desbloquear un despliegue.

## Identidad, autorización y API

La referencia es exclusivamente la Página 3 del diagrama oficial, junto con
las contribuciones existentes y el [PR #1 de Checkov](https://github.com/cvillenaf1-cypher/servitech-infraestructura-aws/pull/1).
No se incorpora el diagrama al repositorio. La región predeterminada es
`us-east-2`; la región efectiva todavía depende de la configuración de despliegue.
`api_stage_name` debe coincidir con el workspace `dev` o `prod`; `default`
no puede desplegar. Se conservan las siete Lambda y las protecciones de datos.

### Ambientes y despliegue manual

Una cuenta principal y región compartidas; recursos con prefijos `servitech-dev`
y `servitech-prod`. Los presets públicos están en `terraform/environments/`.
Los permisos Lambda, origen CloudFront y WAF usan el stage de su propia API.
RDS, Cognito, VPC, buckets, claves y configuración del portal son independientes.

| Root / workspace | Bucket (configuración externa) | Clave S3 exacta |
| --- | --- | --- |
| Principal / dev | `TF_STATE_BUCKET` principal | `env:/dev/lab09/dev/terraform.tfstate` |
| Principal / prod | mismo bucket principal | `env:/prod/lab09/dev/terraform.tfstate` |
| Histórico / default, bloqueado | bucket anterior | `lab09/dev/terraform.tfstate` |
| Destino Backup / prod | bucket exclusivo de la segunda cuenta | `env:/prod/servitech/backup/terraform.tfstate` |

Se conserva intencionalmente `lab09/dev/terraform.tfstate`, incluso para PROD;
`workspace_key_prefix = "env:"` hace explícito el valor histórico del
[backend S3](https://developer.hashicorp.com/terraform/language/backend/s3).
Los lockfiles añaden `.tflock` a cada clave. No se ha leído ni movido estado remoto.
Detener los workflows heredados antes de la transición. Antes de habilitar
despliegues, inventariar los objetos/versiones existentes
(también el posible `env:/prod/lab09/dev/terraform.tfstate`), guardar respaldo y
decidir qué estado contiene realmente DEV. Si vive en `default`, necesita una
transición administrativa aprobada hacia `dev`, conservando el original fuera
de escritura. No copiarlo a dos estados activos ni iniciar un DEV vacío sobre
recursos existentes. Cambiar `servitech-default` a `servitech-dev` puede exigir
una migración de recursos/datos: detenerse ante reemplazos de RDS/Cognito.
La inicialización de Actions usa `-reconfigure`, nunca `-migrate-state`, y no
crea workspaces explícitamente; preparar sus estados antes de habilitarla.

Crear [GitHub Environments](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments)
`dev-plan`/`dev` (solo `development`) y `prod-plan`/`prod` (solo `main`).
Los sufijos `-plan` son Environments GitHub, nunca workspaces Terraform:
solo existen `dev` y `prod`. `prod` mantiene revisores para apply,
impedir autoaprobación/bypass y protección de `main`;
comprobar que el plan de GitHub permite esas reglas antes de habilitarlo.
En **cada** Environment configurar, sin usar secretos globales compartidos:

| Tipo | Nombres y contenido |
| --- | --- |
| Variables | `AWS_REGION`, `AWS_ACCOUNT_ID` (misma cuenta principal), `TF_STATE_BUCKET` (mismo bucket), `DEPLOYMENT_READY=true` solo tras la preparación administrativa |
| Rol exclusivo por operación | Solo `AWS_PLAN_ROLE_ARN` en `dev-plan`/`prod-plan`; solo `AWS_DEPLOY_ROLE_ARN` en `dev`/`prod`. Cuatro roles distintos; sin copias globales de estos secretos ni del antiguo `AWS_ROLE_ARN` |
| Secreto obligatorio común | `DATABASE_APP_SECRET_ARN` propio de DEV o PROD, con el mismo valor en su pareja plan/apply |
| Secreto de configuración | `TF_CONFIG_JSON`: objeto JSON; DEV admite `{}`; PROD exige `{"api_gateway_logging":{"existing_cloudwatch_role_arn":"<ARN real obtenido de DEV>"}}` |

Mantener idénticos variables y parámetros Terraform en cada pareja plan/apply;
solo cambia el rol. Una diferencia de configuración obliga a revisar otra huella.

El workflow inyecta todas las variables obligatorias (`primary_account_id`,
`database_app_secret_arn`) y región; el preset fija stage y propietario de logs.
`TF_CONFIG_JSON` permite `database_app_secret_kms_key_arn`, `database_storage_kms_key_arn`,
`create_database_storage_kms_key`, `lambda4_reserved_concurrency`, `log_retention_days`,
`operational_alarm_actions`, `sms_relevant_states`, `frontend_domain`,
`backup_configuration`, `backup_copy` y el ARN del rol regional; se mantienen los
defaults del módulo cuando se omiten. Dominios DEV/PROD distintos y zona existente;
ACM se genera en `us-east-1`. SMS y Backup siguen desactivados sin acuerdo explícito.
El preset PROD crea una CMK RDS para instalaciones nuevas. Para una RDS existente,
conservar sus valores reales mediante `TF_CONFIG_JSON`; no usar el preset para
cambiar su cifrado ni forzar un reemplazo. Una clave `aws/rds` exige una futura
migración de datos aprobada antes de habilitar la copia entre cuentas.

Configurar [OIDC en IAM](https://docs.github.com/en/actions/how-tos/secure-your-work/security-harden-deployments/oidc-in-aws)
con `StringEquals` para audiencia `sts.amazonaws.com` y un único sujeto exacto
por rol: `repo:<owner>/<repo>:environment:dev-plan`, `...:prod-plan`, `...:dev`
o `...:prod`, respectivamente. Los roles apply solo confían en `dev`/`prod`,
nunca en `*-plan`, sujetos antiguos de rama ni comodines. Los roles plan no
reciben `sts:AssumeRole` hacia roles apply; estos tampoco confían en los roles
plan como principales AWS. Retirar autorizaciones heredadas que permitan ese
salto. Esta separación requiere actualizar las políticas reales externamente.
Roles separados por ambiente/operación: plan solo lectura de recursos y estado;
ambos necesitan crear/eliminar únicamente su `.tflock`. Despliegue escribe solo
su clave de estado; ninguno debe borrar el state. Limitar `s3:ListBucket` a los
prefijos necesarios para workspaces y KMS a la clave del backend; restringir
acciones de recursos a su prefijo, región y cuenta, `iam:PassRole` a roles/servicios
previstos y permisos globales a CloudFront/WAF/ACM necesarios. Solo el rol DEV
puede gestionar `/account` de API Gateway; PROD no debe modificarlo. Las políticas
IAM reales y el bucket cifrado/versionado con bloqueo son requisitos externos.

`deploy-dev.yml` sirve ambos ambientes: ejecutar manualmente `plan`, revisar
acciones y valores completos mediante acceso administrativo privado y registrar
el SHA/huella del resumen. Ejecutar después `apply` desde la misma revisión con
`reviewed_commit` y `reviewed_digest`. El nuevo plan completo (incluidos valores
sensibles, estado y configuración, salvo timestamp y metadatos de sesión STS
del datasource de identidad; su cuenta sí se compara) debe producir la misma
huella; si cambia, repetir la revisión. No se suben planes, JSON ni logs privados;
se eliminan del runner. El resumen publica solo tipos/nombres estáticos/acciones.
Para comprobar valores completos, reproducir el plan privado con Terraform 1.16.2,
los mismos ZIP, presets y configuración y credenciales del rol plan. Usar
`AWS_PROFILE` o credenciales temporales, sin cambiar la variable `aws_profile`.
Revisar el plan con `terraform show` y exportar su JSON a un archivo privado.
Con `TF_OPERATION=plan`, `TF_WORKSPACE=dev|prod`, `GITHUB_SHA` igual al SHA
revisado y los mismos `TF_STATE_BUCKET`, `AWS_ACCOUNT_ID` y `AWS_REGION`, definir
`TF_PLAN_JSON` y `GITHUB_STEP_SUMMARY` como rutas privadas y `REVIEWED_COMMIT`/
`REVIEWED_DIGEST` con el SHA/huella del resumen de Actions. Ejecutar
`python scripts/terraform_release.py verify`: exige exactamente la misma huella
con la misma normalización que apply, sin necesitar el rol de despliegue.
Si difiere, detenerse y repetir plan/revisión. No adjuntar plan/JSON a Actions
ni al repositorio; eliminarlos del equipo tras la revisión privada.
Concurrencia por ambiente y bloqueo S3 serializan operaciones sobre el estado.
CI de PR no usa AWS/OIDC, backends ni pruebas contra el servicio desplegado.

DEV es el único propietario del ajuste regional de logs. Adoptar/importar allí
el ajuste y su rol preexistentes, sin duplicarlos; luego entregar el output
`api_gateway_cloudwatch_role_arn` a PROD. Mantener la misma región en ambos.
Backup se prepara administrativamente en el root separado, workspace `prod`,
con sesión/perfil, bucket y directorio de inicialización propios de la segunda
cuenta (nunca los del workflow principal). Si existe estado local del destino
(`terraform/backup-destination/terraform.tfstate`, o `terraform.tfstate.d/<workspace>/terraform.tfstate`),
respaldarlo y aprobar por separado su traslado antes de usar el backend S3 nuevo.
Sus entradas obligatorias son `region`, `destination_account_id`, `source_account_id`,
`organization_id`, `source_backup_role_arn` y `vault_name`. Coordinar la creación
del rol Backup de PROD y el vault destino antes de configurar `backup_copy` con
sus outputs `vault_arn`/`kms_key_arn`; no activar copia hasta verificar Organizations,
regiones y políticas. No se crean Organizations ni se habilitan servicios aquí.

Según las referencias locales, los tres commits exclusivos de `origin/development`
son `d064ea1` y `932dd90` (merges de workflows) y `5fb3169` (commit vacío).
Antes de incorporar esta rama mediante PR, actualizar/verificar referencias y
comparar los dos padres de esos merges. Integrar por PR coordinado conservando
la historia de `development` y resolver workflows con esta configuración manual;
no hacer cherry-pick ciego de merges, reset ni reemplazar development con main.
No se ha fusionado ninguna rama ni incorporado commits automáticamente.

### Integración final y requisitos de despliegue

- Siete Lambda: el trabajador anterior vive ahora en
  `lambda/shared/outbox_dispatch.py`, dentro de ActualizarEstado. Scheduler
  usa IAM cada minuto; la entrada interna no se acepta por HTTP. Conserva
  reservas, `SKIP LOCKED`, reintentos y el UUID original después del COMMIT.
- EventBridge invoca directamente PublicarTiempoReal y EnviarNotificacion.
  Una SQS Standard recibe fallos de entrega y destinos Lambda OnFailure.
  `scripts/replay_dlq.py` inspecciona sin cuerpos/PII; solo reenvía un ID
  revisado con `--message-id` y `--execute`, sin regenerar el evento.
  Usa un archivo JSON local con el output `dlq_replay_config` y un operador
  al que se asocie `dlq_operator_policy_arn`. No hay consumidor automático.
- Las colas anteriores `notificaciones` y `tiempo_real_dlq` se desvinculan
  del estado con `destroy = false`: revisar y drenar sus mensajes antes de
  eliminarlas manualmente. No se borra su contenido durante la transición.
- AppSync autoriza cada suscripción por servicio mediante ConsultarServicio.
  Lambda 6 vuelve a leer asignaciones y grupos Cognito al publicar por destinatario;
  Cliente recibe solo por propiedad; asignaciones de sede solo habilitan Técnico
  o Administrador del mismo rol. El avance por evento se guarda con lease y cursor
  en la tabla DynamoDB existente, para retomar reintentos sin repetir el prefijo.
  el filtro servidor usa el `sub` autenticado. El navegador solo selecciona
  eventId, servicioId, versión y estado, reconecta/renueva sesión y reconsulta
  permisos. La autorización refleja la lectura realizada, sin cancelar una
  publicación ya iniciada ante una revocación concurrente.
- Definir `sms_relevant_states` con estados aprobados: vacío no envía SMS.
  SNS usa PhoneNumber real; `sns:Publish` necesita Resource `*` para SMS directo.
  Completar sandbox/cuota/origen SMS y verificación administrativa del teléfono.
  SNS no tiene reintentos de SDK. Las reservas PUBLICANDO/REVISION no vencen ni
  se reenvían automáticamente, incluso ante timeout o fallo posterior a Publish.
  En `replay_dlq.py`, `--sms-resolution close|retry --review-id <referencia>` exige
  selección y ejecución explícitas: cierra sin afirmar entrega o autoriza un único
  nuevo intento tras revisar la aceptación de SNS. No se garantiza exactamente una entrega.
- Definir `backup_configuration` (cron UTC, retenciones y ventanas); null deja
  Backup desactivado hasta esa decisión. Incluye RDS y S3 versionado/EventBridge.
  Crear primero el destino mediante el root separado `terraform/backup-destination`.
  `backup_copy` requiere los ARN reales, cuentas distintas de la misma Organizations,
  habilitación desde la cuenta de administración, SCP/vault/key policies y regiones
  compatibles. La CMK **actual** de RDS debe ser CUSTOMER y estar compartida;
  si usa `aws/rds`, hace falta una migración de cifrado/restauración separada.
  Para una instalación nueva, usar `create_database_storage_kms_key` o
  `database_storage_kms_key_arn`; la primera incluye políticas de uso/grants para
  destino al activar `backup_copy`. Las CMK externas requieren compartir su política
  fuera de este módulo. `organization_id`, confirmaciones y ventanas/retenciones
  enteras se validan. Nunca se cambia silenciosamente el cifrado de RDS existente:
  `prevent_destroy` bloquea el reemplazo, así como la destrucción de las claves/vaults.
- Logs Lambda/API/WAF/CloudFront v2: `log_retention_days = 14`, configurable.
  Se excluyen cuerpos, JWT, cookies y queries de los logs de aplicación/acceso;
  WAF sustituye además los fragmentos de Body en RuleMatchDetails.
  `operational_alarm_actions` conecta acciones aprobadas; vacío deja alarmas
  sin avisos externos. Importar logs preexistentes y coordinar el ajuste regional
  compartido de API Gateway antes del despliegue. `api_gateway_logging` no administra
  el singleton por defecto: los estados consumidores indican `existing_cloudwatch_role_arn`.
  Solo el estado propietario usa `manage_regional_account = true`. Las direcciones
  anteriores del ajuste/rol se desvinculan sin destruir; adoptar/importar en ese
  propietario antes de crear recursos con los mismos nombres.
- Las reglas heredadas del SG `lambda` se conservan: ninguna Lambda declarada
  lo consume, pero verificar consumidores externos/aprovisionamiento requiere AWS.
  Las Lambda privadas declaradas usan RDS Proxy con IAM y TLS verify-full.
- Pendientes externos DEV/PROD: confirmar estados, cuentas, roles OIDC,
  secretos, dominio/ACM y datos/asignaciones reales; plan revisado,
  migraciones, drenaje de colas antiguas, pruebas de restauración y pruebas reales
  de login, WSS, CORS, fallos y SMS. Nada de esto se acredita con validate local.
  La transición requiere desplegar primero código/permisos/checkpoints y cambiar
  Scheduler/destinos; drenar/revisar las colas antiguas antes de retirar su mapping
  y el trabajador/roles anteriores. Reconciliar reservas SMS heredadas inciertas y
  retirar su TTL antes del corte; no reenviarlas ni borrarlas para desbloquearlo.

### Cognito y sedes

- User Pool con alta administrativa, grupos exactos `Cliente`, `Técnico` y
  `Administrador`, sin roles IAM asociados. App Client público sin secreto,
  login SDK/SRP, sin dominio de User Pool ni OAuth. TOTP opcional; contraseñas
  de 12 caracteres con complejidad y vigencia temporal de 3 días.
- ID/access tokens: 15 minutos; refresh: 1 día. El App Client solo escribe
  `name`; no puede cambiar contacto, indicadores de verificación ni permisos.
  Outputs: `cognito_user_pool_id`, `cognito_user_pool_arn`, `cognito_app_client_id`.
- Identidad estable: `sub` opaco, sin normalizar. No se crea `custom:sede_id`.
  La migración aditiva 003 crea `sedes` y `usuario_sede_rol`, con PK compuesta
  `(usuario_sub, sede_id, rol)`, FK a `sedes` e índice `(sede_id, rol)`.
  Admite múltiples roles y sedes; ambos registros quedan inactivos por defecto.
- `servitech_app` solo lee las nuevas tablas. El script de permisos revoca
  concesiones directas y por columna a la app/PUBLIC y rechaza escritura
  heredada o propiedad administrativa. Las asignaciones se gestionan con una
  identidad administrativa separada; no se crean usuarios ni sedes ficticias.
  Revisar también funciones externas SECURITY DEFINER y cambios futuros de IAM/SQL.
- Las migraciones 001/002 y los históricos permanecen intactos. No se añade FK
  desde `servicios` ni se rellenan propietarios o sedes automáticamente.

| Operación | Cliente | Técnico / Administrador |
| --- | --- | --- |
| Registrar | Para sí mismo, indicando `sede_id` catalogada y activa | Solo si también tiene el grupo Cliente, siempre para sí mismo |
| Consultar / subir o descargar evidencia | Servicio propio en sede válida y activa; sin asignación operativa | Grupo Cognito y asignación activa del mismo rol en la sede activa |
| Diagnóstico / estado | Denegado por el rol Cliente | Grupo Cognito y asignación activa del mismo rol en la sede activa |
| Administrar asignaciones o cambiar propietario/sede | No disponible en la API | No disponible en la API |

No hay acceso global del Administrador ni propagación de privilegios entre sedes.
Los servicios sin propietario válido o sede activa se deniegan, incluido el
histórico incompleto. La regularización requiere intervención administrativa.

### Módulo y flujos

`lambda/shared/servitech_authz.py` se empaqueta con las Lambda. Lee solo
`requestContext.authorizer.claims`, conserva `sub` y admite grupos como CSV o
lista de strings exactos. Rechaza `Tecnico`, grupos desconocidos y cadenas con
comillas/corchetes. El [ejemplo REST de AWS](https://aws.amazon.com/blogs/mobile/new-real-time-multi-group-app-with-aws-amplify-graphql-build-a-twitter-community-clone/)
usa CSV; el [token Cognito](https://docs.aws.amazon.com/cognito/latest/developerguide/amazon-cognito-user-pools-using-the-id-token.html)
contiene una lista. Confirmar el formato del evento real durante el despliegue.
El módulo confía en API Gateway/IAM: no verifica firmas JWT ni acepta identidad
proporcionada por body o cabeceras arbitrarias. No exponer invocación directa
sin IAM; nunca reenviar claims del navegador sin pasar por el autorizador.

Los filtros parametrizados de propiedad/rol/sede forman parte del SELECT,
INSERT o UPDATE. Se deniega por defecto y no se cachean permisos. Una consulta
sin fila autorizada devuelve 404, sin distinguir ausencia de falta de acceso;
claims inválidos devuelven 401/403 y fallos de infraestructura 500/503.
La autorización usa la vista de permisos de la sentencia SQL; una revocación
concurrente no cancela una operación ya iniciada ni una URL prefirmada emitida.
No se añaden protocolos de bloqueos asesores ni mecanismos administrativos nuevos.

`ActualizarEstado` conserva el bloqueo de servicio y la transacción
estado + historial + outbox. Recomprueba el filtro en el UPDATE y consulta al
propietario en Cognito mediante el endpoint privado existente: `ListUsers`
resuelve el username y `AdminGetUser` valida sub, cuenta habilitada, teléfono
E.164 y `phone_number_verified=true`. Una comprobación fallida revierte todo;
solo se publica después del commit. Lambda 4 también despacha el outbox pendiente.
El endpoint/IAM siguen limitados al rol Lambda 4, pool y operaciones de lectura.

`GestionarEvidencias` invoca sincrónicamente a `ConsultarServicio` con IAM limitado
a su ARN y exige una respuesta válida para el servicio antes de firmar una URL.
Según Página 3, Lambda 5 queda fuera de la VPC: ya no consulta PostgreSQL ni
necesita permisos RDS/ENI; conserva acceso limitado a `servicios/*` de S3.
No se añade NAT ni endpoint. Las URL duran 300 segundos, preservan tipos
JPG/PNG/PDF y claves por servicio. S3 mantiene su CORS restringido al frontend.

### API y validación

| Método | Ruta | Lambda |
| --- | --- | --- |
| POST | `/servicios` | RegistrarServicio |
| GET | `/servicios/{id}` | ConsultarServicio |
| PATCH | `/servicios/{id}/diagnostico` | ActualizarDiagnostico |
| PATCH | `/servicios/{id}/estado` | ActualizarEstado |
| POST | `/servicios/{id}/evidencias` | GestionarEvidencias |

Las cinco rutas usan el autorizador Cognito del pool existente y un **ID token**
del App Client configurado en `Authorization`; el autorizador comprueba `aud`.
OPTIONS es público. Preflight, errores de Gateway y respuestas Lambda permiten
`Authorization`, `Content-Type` y los métodos usados. Se conserva origen `*`
sin cookies; acotarlo al origen aprobado al completar el frontend.
Se reutilizan API, recursos y stage. Se incorporan las correcciones aplicables
CKV_AWS_237 (ciclo de vida REST API) y CKV_AWS_73 (X-Ray del stage) del PR #1,
sin fusionar ni copiar cambios ajenos a este alcance.

Validación local: `python -B -m unittest discover -s tests -v`, pruebas SQL
explícitas en `tests/integration/check_authz_postgres.py`, empaquetado mediante
`scripts/build_lambdas.ps1` o `scripts/build_lambdas_ci.sh`, `terraform fmt -check`,
`terraform validate` y `git diff --check`. Ambos empaquetadores incluyen el módulo
en la raíz de los siete ZIP y limpian solo sus directorios temporales.
No ejecutar ambos simultáneamente. ZIP, results.xml e informes no se incluyen en Git.

El portal inicia sesión por SRP, admite contraseña temporal y TOTP ya enrolado,
y envía el ID token a `/api/*` en el mismo origen. Los tokens solo viven en memoria;
recargar exige iniciar sesión. El alta, recuperación y enrolamiento MFA siguen
siendo administrativos. SDK `amazon-cognito-identity-js` 6.3.22 vendorizado desde
su paquete oficial npm, con integridad SHA-512 verificada y licencias incluidas.

CloudFront conserva S3 privado/OAC y añade API Gateway sin caché, reenviando
`Authorization` sin el Host del visitante. `/api/servicios` llega a `/dev/servicios`.
`frontend_domain = null` conserva HTTPS con el dominio de CloudFront. Para usar
dominio propio, configurar `frontend_domain` con `name` (FQDN real) y `zone_id`
(zona pública existente y delegada): Terraform valida ACM en `us-east-1` por DNS
y crea alias A/AAAA. No se registra un dominio ni se crea otra zona. Si ya existen
certificado o registros equivalentes, coordinar su importación antes de aplicar.
El bucket frontend tiene versionado habilitado, recuperado del PR #1 de Checkov.

WAF protege CloudFront (`CLOUDFRONT`, `us-east-1`) y la API (`REGIONAL`, stage
`dev`). Ambas ACL aplican `AWSManagedRulesCommonRuleSet` sin excepciones; esta
política base es una decisión técnica, no una lista de reglas del diagrama.
El grupo bloquea cuerpos mayores de 8 KiB; las evidencias siguen subiendo
directamente a S3. Validar tráfico legítimo antes de producción. Se habilitan
métricas sin muestrear solicitudes con JWT, logs protegidos y alarmas operativas
con retención configurable de 14 días.

Pendientes de despliegue: aplicar las migraciones con autorización; cargar sedes,
usuarios y asignaciones reales; definir dominio/zona si se requieren; comprobar
login, región, permisos AWS, conectividad, CORS y eventos reales.
El flujo real de verificación telefónica/SMS sigue pendiente; no se simula.
Las protecciones `prevent_destroy` y `deletion_protection=ACTIVE` bloquean
`destroy-dev.yml`: el procedimiento controlado de DEV se resolverá por separado.
Las retenciones heredadas se unifican en `log_retention_days` (14 días).

## Arquitectura

```text
Navegador ──HTTPS──> CloudFront ──> S3 privado (HTML, CSS y JavaScript)
    │
    └──HTTPS──> API Gateway /dev
                    ├── POST /servicios ──> Lambda RegistrarServicio ──> PostgreSQL
                    └── GET /servicios/{id} ──> Lambda ConsultarServicio ──> PostgreSQL
                                                │
                                                └── CloudWatch Logs (14 días)
```

El esquema anterior resume el MVP inicial. Ahora el navegador llama a `/api/*`
en CloudFront, que reenvía a API Gateway `/dev`. Las Lambda de datos acceden
a PostgreSQL dentro de la VPC; la base de datos no es pública.

## Estado y dependencias de integración

- Los recursos de CloudFront, S3, API Gateway, las dos Lambdas y PostgreSQL están
  definidos en el código. Esto no confirma que estén desplegados.
- La inspección inicial detectó que faltan `build/registrar_servicio.zip` y
  `build/consultar_servicio.zip`. Sin ellos, `terraform validate` falla en
  `terraform/lambdas.tf`, en las llamadas a `filebase64sha256`.
- Terraform publica `config.js` con los IDs públicos de Cognito. El frontend
  accede mediante `frontend_api_url`; no contiene secretos ni una URL API manual.
- Los grupos de logs y los outputs de esta rama deben incluirse en un despliegue
  coordinado. Si los grupos ya existen en AWS y no están en el estado compartido,
  el equipo debe coordinar su importación antes de aplicar; no borrarlos para
  resolver el conflicto.

## Requisitos y acceso

- Git.
- AWS CLI con el perfil SSO `servitech` configurado.
- Terraform compatible con la configuración del repositorio y el bloqueo S3
  `use_lockfile` del backend existente.
- Python con `venv` y acceso al índice de paquetes para ejecutar el empaquetador
  existente `scripts/build_lambdas.ps1`.
- PowerShell para los comandos de esta guía y el script de prueba.

| Configuración | Valor |
| --- | --- |
| Perfil AWS | `servitech` |
| Cuenta AWS | `694188424284` |
| Región predeterminada del código | `us-east-2`; despliegue efectivo pendiente de verificar |
| Región de IAM Identity Center | `us-east-2` |
| Workspace compartido | `dev` |
| Rama de monitoreo | `feat/monitoring-mvp` |

Desde la raíz del repositorio, iniciar sesión y comprobar la cuenta:

```powershell
aws sso login --profile servitech
aws sts get-caller-identity --profile servitech --query Account --output text
```

Confirmar el ID real contra `AWS_ACCOUNT_ID` de la cuenta principal. La sesión
de Backup debe ser distinta. La región predeterminada del código es `us-east-2`;
esto no confirma la región efectiva de los recursos desplegados.

## Preparación y validación

El responsable de las Lambdas debe generar los paquetes reales con el script
existente, desde la raíz del repositorio:

```powershell
.\scripts\build_lambdas.ps1
```

El script empaqueta las dependencias Linux de Python 3.12 para las siete funciones.
Los ZIP de `build/` son artefactos locales ignorados por Git. No usar archivos
vacíos ni cambiar `lambdas.tf` para ocultar el error de validación.

Después, entrar en la carpeta de Terraform:

```powershell
Set-Location .\terraform
terraform init -reconfigure -backend-config="bucket=$env:TF_STATE_BUCKET" -backend-config="region=$env:AWS_REGION"
terraform workspace select dev
terraform workspace show
```

Solo tras reconciliar el inventario histórico: utilizar el backend S3 definido
y el workspace existente `dev` (o `prod`, con su preset). No inicializar sobre
estados desconocidos ni crear un workspace vacío para resolver un error.
Configurar las entradas privadas fuera de Git: cuenta, secreto y opciones
reales en un archivo privado (incluido el objeto completo `api_gateway_logging`,
con `manage_regional_account=true` solo para DEV). Aplicar primero el preset
del ambiente y después ese archivo, igual que en Actions; sus valores deben
coincidir con los del Environment. No guardar el archivo privado en Git.

Formatear únicamente los archivos Terraform de esta responsabilidad y comprobar
el formato del conjunto sin modificar archivos de otros integrantes:

```powershell
terraform fmt monitoring.tf outputs.tf
terraform fmt -check
terraform validate
terraform plan -input=false -var-file=environments/dev.tfvars -var-file=$env:TF_CONFIG_FILE
```

Revisar el plan completo: el estado remoto es compartido y el plan puede incluir
cambios de otros integrantes. Detenerse ante eliminaciones, reemplazos o cambios
inesperados y coordinarlos con el equipo. Los errores de dependencias ajenas deben
reportarse a su responsable, sin crear recursos sustitutos.

## Despliegue coordinado

**`terraform apply` requiere aprobación explícita y coordinación del equipo:**
afecta el estado remoto compartido. Ejecutar solamente después de resolver las
dependencias y revisar el plan en la cuenta y el workspace correctos:

```powershell
terraform apply
```

El bloqueo del backend no sustituye la coordinación entre integrantes.

## Outputs y acceso al frontend

Desde `terraform/`, después del despliegue coordinado:

```powershell
terraform output
terraform output -raw frontend_url
terraform output -raw api_url
terraform output -raw database_endpoint
terraform output -raw frontend_bucket
terraform output -raw aws_region
terraform output -raw environment
```

| Output | Contenido |
| --- | --- |
| `frontend_url` | URL HTTPS de CloudFront |
| `api_url` | URL base real de API Gateway, incluido `/dev` |
| `database_endpoint` | Host y puerto de PostgreSQL, accesibles desde la VPC |
| `frontend_bucket` | Nombre del bucket S3 privado |
| `aws_region` | Región configurada; por defecto `us-east-2` |
| `environment` | Workspace actual; debe ser `dev` |

Estos outputs no incluyen contraseñas, tokens, credenciales ni el ARN del secreto.
Los outputs se leen del estado: antes de aplicar estos cambios pueden no existir.

Para abrir el frontend:

```powershell
$frontendUrl = terraform output -raw frontend_url
if ($LASTEXITCODE -ne 0) { throw 'No se pudo obtener frontend_url.' }
Start-Process $frontendUrl
```

Usar CloudFront para acceder al sitio; el bucket S3 es privado. Si aparece el
aviso de API sin configurar, completar la dependencia de frontend indicada arriba.

## Contrato de RDS Proxy

RDS Proxy usa las dos subredes privadas de datos, el SG `aws_security_group.rds_proxy`
y la instancia Multi-AZ `aws_db_instance.postgres`. El proxy exige IAM y TLS a
los clientes. Para abrir sesiones en PostgreSQL usa el secreto de `servitech_app`.
Las dos Lambda del MVP conservan su ruta directa durante la transición.

### Preparación para el despliegue

1. Para un entorno nuevo, generar la contraseña fuera de Terraform y
   preregistrar el secreto dedicado en Secrets Manager, en la misma cuenta
   y región. Su versión `AWSCURRENT` contiene `username` igual a
   `servitech_app` y `password` con esa credencial. El secreto puede existir
   antes que el usuario PostgreSQL. Entregar solo su ARN mediante
   `TF_VAR_database_app_secret_arn`. Si usa una clave KMS propia, entregar
   también `TF_VAR_database_app_secret_kms_key_arn` y coordinar la política
   de clave para el rol del proxy.
2. Con el código actual, los paquetes Lambda y el backend y workspace
   previstos, preparar un primer plan manual de arranque limitado a RDS y
   sus dependencias con `terraform plan -input=false -target=aws_db_instance.postgres
   -var-file=environments/dev.tfvars -var-file=$env:TF_CONFIG_FILE` (usar
   `prod.tfvars` para PROD y conservar ambos archivos para el plan completo).
   Usar ese alcance solo para este arranque excepcional. Revisar y autorizar
   el plan antes de ejecutarlo. Esperar a que la instancia privada Multi-AZ
   esté disponible y conservar el mismo estado para el plan completo.
3. Instalar el esquema y aprovisionar `servitech_app` desde una ruta
   administrativa privada siguiendo la sección SQL. Asignarle mediante
   el prompt interactivo la misma contraseña del secreto ya registrado.
   Confirmar que el rol puede iniciar sesión antes de crear el proxy.
4. Preparar y revisar un plan completo, sin `-target`, con el mismo código,
   backend, workspace y ARN de secreto. Confirmar `iam:PassRole` para el
   rol dedicado, la versión de PostgreSQL, los IDs de zona compatibles
   con RDS Proxy y las IP libres. Conservar la base predeterminada
   `postgres`. Tras un despliegue autorizado, verificar la salud del
   destino y probar una conexión IAM con verificación TLS.

Cada ambiente requiere su propio secreto, con nombre `servitech-dev-…` o
`servitech-prod-…` (también se admite `/` tras el prefijo), de su cuenta/región.
Si el secreto histórico no cumple esa separación, conservarlo y preparar uno
independiente sin borrar el anterior. Registrar su ARN en el Environment y
mantener su contraseña sincronizada administrativamente con `servitech_app`.
Aplicar las migraciones SQL existentes en orden, incluyendo sedes/asignaciones,
desde la ruta privada administrativa; no se ejecutan en Actions. Tras crear el
pool Cognito de cada ambiente, crear usuarios, verificar atributos/teléfonos y
asignar grupos y sedes con los `sub` de ese pool (no copiar identidades de DEV
a PROD). Completar el arranque PostgreSQL y la revisión de estados antes de
marcar `DEPLOYMENT_READY=true`; la carga de usuarios/datos y las pruebas reales
siguen siendo pasos administrativos para habilitar el servicio.

El pool empieza con un máximo del 80 % de `max_connections` para dejar margen
al acceso directo del MVP y a la administración. Mantiene hasta un 40 % de
`max_connections` en conexiones ociosas para reutilizarlas. La espera para
obtener una conexión es de 5 s para dejar margen dentro del timeout de 15 s del
MVP. El proxy cierra clientes inactivos tras 300 s. Ajustar estos valores
después de medir el uso y la latencia de préstamo en el entorno real.

### Gordillo · conexión de las Lambda 1–4

- Usar las subredes privadas de aplicación y
  `aws_security_group.rds_proxy_client.id` (output
  `database_proxy_client_security_group_id`). Para Lambda 4, añadir
  `aws_security_group.lambda4_publisher.id` para el endpoint de EventBridge.
- Configurar `DB_HOST` con `database_proxy_endpoint`
  (`aws_db_proxy.postgres.endpoint`), `DB_PORT` con `database_port` (5432),
  `DB_NAME` con `database_name` (`servitech`) y `DB_USER` con
  `database_app_username` (`servitech_app`). Configurar `DB_SSLROOTCERT` con
  la ruta al PEM de raíces de Amazon Trust Services disponible en el paquete.
- Generar el token IAM con el SDK para cada conexión física nueva usando el
  hostname real del proxy, puerto, usuario y región efectiva (`AWS_REGION`).
  Pasar el token como contraseña al driver y usar `sslmode=verify-full` con
  `sslrootcert` apuntando al PEM. Mantener los tokens fuera de los logs.
- Autorizar `rds-db:connect` en cada rol consumidor usando como recurso
  exclusivo `database_proxy_connect_arn`. Ese ARN usa el ID `prx-...` y
  `servitech_app`. Los outputs `database_proxy_arn` y `database_instance_arn`
  identifican los recursos de infraestructura.
- Antes de migrar las dos Lambda existentes, preparar el esquema y retirar
  su DDL de arranque. Verificar registro y consulta por el proxy antes de
  retirar, en una fase posterior, las reglas directas del MVP y su permiso
  de lectura del secreto maestro.

## Esquema PostgreSQL e historial

En una instalación nueva, el rol de migraciones ejecuta `psql -X -v
ON_ERROR_STOP=1 -f sql/schema.sql` sobre la base `servitech`. Este punto de
entrada de psql crea la tabla base e incluye las tres migraciones. Si el MVP ya creó
`public.servicios`, ejecutar `psql -X -v ON_ERROR_STOP=1 -f
sql/migrations/001_servicios_historial.sql` si la fase 3 aún está pendiente,
y luego `psql -X -v ON_ERROR_STOP=1 -f sql/migrations/002_servicio_outbox.sql`
y `psql -X -v ON_ERROR_STOP=1 -f sql/migrations/003_sedes_asignaciones.sql`.
Si 001 y 002 ya están aplicadas, ejecutar únicamente 003. No se reescriben las
migraciones anteriores. Para aprovisionar `servitech_app` con el script actualizado,
las tres migraciones deben estar aplicadas previamente.
Cada migración aplica sus cambios en una transacción y se puede volver a
ejecutar sobre el mismo esquema. Si `servitech_app` ya existe, la identidad
autorizada debe ejecutar `psql -X -v ON_ERROR_STOP=1 -f sql/grant_servicio_outbox.sql`
después de la migración 002 para otorgar los permisos adicionales. La migración
003 incluye `sql/grant_sedes_lectura.sql` y comprueba los permisos de las nuevas
tablas; ante una excepción, no se confirma ninguno de sus cambios. Las versiones
anteriores de esquema y datos permanecen intactas.
Coordinar la ventana porque `ALTER TABLE` puede bloquear temporalmente el
acceso y la creación de índices puede tardar según el volumen.

| Tabla | Contrato |
| --- | --- |
| `public.servicios` | Conserva `id` entero autogenerado, `cliente`, `equipo`, `descripcion` y `fecha_registro`. Añade `numero_serie` (texto), `fecha_recepcion` (timestamp con zona), `diagnostico` y `tratamiento` (texto), `presupuesto` (importe numérico finito y no negativo), `estado` (texto), `version` (entero de 64 bits, inicialmente 0), `cliente_sub` (identificador de propietario, `clienteSub` en el contrato de aplicación) y `sede_id` (identificador de sede). Los campos nuevos salvo `version` admiten NULL, de modo que los registros e INSERT del MVP siguen siendo válidos. |
| `public.servicio_estado_historial` | Una fila por versión de cambio de estado. Clave primaria `(servicio_id, version)`, que también indexa el historial por servicio y versión. `servicio_id` referencia a `servicios.id` y `version` es positiva. `estado_anterior` admite NULL para un servicio sin estado previo. `estado_nuevo` es obligatorio. `actor_sub` admite NULL y `cambiado_en` se genera en la base. |

`RegistrarServicio` debe enviar los datos de recepción y propiedad que tenga
verificados. `ConsultarServicio` puede filtrar por `cliente_sub` y `sede_id`
mediante los índices previstos y debe aplicar las reglas de acceso del equipo
con la identidad autenticada. Un campo de propiedad o sede nulo requiere
resolución antes de usarlo como evidencia de acceso. Quedan por definir el
catálogo y las transiciones de estados, la moneda del presupuesto, el
contenido real del catálogo de sedes. La fuente de roles es Cognito y su alcance
por sede se registra en PostgreSQL y ya se comprueba en las Lambda. El Cliente
accede a sus propios servicios en una sede activa sin asignación operativa.
El SQL no inventa esos valores.

`ActualizarDiagnostico` utiliza `diagnostico`, `tratamiento` y `presupuesto`.
`ActualizarEstado` debe leer y bloquear la fila del servicio con `SELECT ...
FOR UPDATE` dentro de una transacción, comparar la versión esperada y, si
coincide, incrementar `version`, actualizar `estado` e insertar en el historial
la versión resultante y los estados anterior y nuevo. Si falla cualquiera
de las escrituras, debe revertir ambas. Por ahora, `version` se usa como
contador de cambios de estado.

### Aprovisionar el usuario y el secreto

1. Usar una sesión administrativa autorizada con conectividad privada hacia
   el endpoint directo de RDS, desde un equipo con acceso privado a la VPC
   o desde un cliente de administración autorizado dentro de ella. Antes de
   operar, coordinar una ruta privada y acceso TCP 5432 desde ese cliente.
   Las reglas actuales solo permiten los SG del MVP y del proxy hacia RDS.
   Verificar el certificado y el hostname de RDS con `sslmode=verify-full` y el bundle
   de CA de RDS. Ejecutar primero el esquema con la identidad de migración.
2. Con una identidad autorizada para administrar roles y otorgar privilegios
   en `servitech`, ejecutar una vez `psql -X -v ON_ERROR_STOP=1 -f
   sql/provision_servitech_app.sql`. El rol se crea con `NOLOGIN`, sin
   `rds_iam`, con permisos de lectura y escritura acotados a las operaciones
   previstas y sin privilegios de propietario ni de DDL persistente. Si el
   script detecta `CREATE` efectivo heredado de `PUBLIC` en la base o el
   esquema, el administrador debe revisar esos permisos antes de repetirlo.
3. Generar la contraseña en un gestor seguro. Asignarla mediante el prompt
   interactivo `\password servitech_app` de psql. Si el secreto ya se registró
   para el arranque, usar su contraseña vigente. Guardar la misma credencial
   en el secreto dedicado al aprovisionar uno por primera vez.
   Mantener la contraseña fuera de SQL, archivos y argumentos de comandos.
   Habilitar el acceso con `ALTER ROLE servitech_app LOGIN;` una vez que el
   secreto esté listo. Comprobar que la versión vigente del secreto coincide
   con el rol SQL antes de habilitar el proxy.
4. Para mantener los privilegios del nuevo usuario, Gordillo deberá retirar
   el `CREATE TABLE IF NOT EXISTS` de ambas Lambda cuando migren al proxy.
   Durante esta fase, las Lambda actuales continúan usando el camino MVP.

## Outbox de EstadoActualizado

La Página 3 enumera literalmente `eventId`, `servicioId`, `clienteSub`,
`estado`, «versión» y «teléfono verificado del destinatario (E.164)».
El contrato JSON usa `version` según el requisito de esta fase y
`telefonoVerificado` como clave técnica para el teléfono, que el diagrama
describe sin asignarle un nombre de campo.

| Campo en el detalle JSON | Columna de `public.servicio_outbox` | Tipo JSON |
| --- | --- | --- |
| `eventId` | `event_id` | Cadena UUID generada por PostgreSQL |
| `servicioId` | `servicio_id` | Entero |
| `clienteSub` | `cliente_sub` | Cadena |
| `estado` | `estado` | Cadena |
| `version` | `version` | Entero |
| `telefonoVerificado` | `telefono_verificado_e164` | Cadena E.164 |

Contrato implementado: source `servitech.servicios`, detail-type
`ServicioEstadoActualizado`. El detalle usa las claves snake_case persistidas;
Lambda 6 las transforma al esquema camelCase de AppSync.

Plantilla JSON del detalle: Los marcadores deben
reemplazarse por valores de la fila persistida. Los dos marcadores numéricos
se sustituyen por enteros JSON.

```json
{
  "event_id": "<UUID registrado>",
  "servicio_id": "<ID entero del servicio>",
  "cliente_sub": "<sub del cliente>",
  "estado": "<estado registrado>",
  "version": "<versión entera registrada>",
  "telefono_verificado_e164": "<teléfono realmente verificado en E.164>"
}
```

### Gordillo · escritura y publicación

1. En la transacción de `ActualizarEstado`, bloquear el servicio y comprobar
   la versión esperada. Actualizar el estado y la versión, insertar el historial
   e insertar el outbox con la misma pareja `(servicio_id, version)`. Derivar
   `servicio_id`, `version` y `estado` de la fila de historial creada y
   `cliente_sub` de la fila de servicio bloqueada, en vez de aceptar esos
   valores por separado en la petición. La FK garantiza la pareja
   servicio-versión. La correspondencia de estado y propietario depende de
   esta escritura. Obtener el teléfono desde la fuente autorizada. El SQL
   valida el formato E.164. Si faltan los datos requeridos o falla alguna
   escritura, revertir la transacción completa.
2. Tras el `COMMIT`, cualquier publicador inmediato debe usar el mismo
   mecanismo de reserva que los reintentos. Usar `PutEvents` únicamente
   después de confirmar también la transacción de reserva, con la sesión
   PostgreSQL fuera de transacción.

### Jhonatan · AWS Backup, despacho y reintentos

- Para seleccionar RDS en AWS Backup, usar el output `database_instance_arn`
  (`aws_db_instance.postgres.arn`). El identificador es
  `aws_db_instance.postgres.identifier`, de forma
  `${local.name_prefix}-postgres`, y figura al final de ese ARN tras
  `:db:`. Validar la clave KMS y la configuración de cuentas antes de
  implementar la copia centralizada.
- La Página 3 prevé que EventBridge Scheduler invoque la Lambda 4 cada
  minuto mediante IAM para despachar pendientes. Coordinar con Gordillo
  una entrada de despacho que use el mismo mecanismo de reserva que la
  publicación inmediata. El rol de Scheduler deberá poder invocar esa
  función. El contrato JSON está en la tabla anterior.

Reservar un lote pequeño en una transacción corta. `$1` es el tamaño
positivo del lote y `$2` es una duración positiva de reserva, suficiente
para el plazo de envío y confirmación del lote. Para publicación inmediata
se puede agregar un filtro por `event_id` a la selección. La reserva consume
un intento aunque el proceso termine antes del envío.

```sql
WITH pendientes AS (
    SELECT event_id
    FROM public.servicio_outbox
    WHERE publicado_en IS NULL AND disponible_desde <= statement_timestamp()
    ORDER BY disponible_desde, creado_en, event_id
    LIMIT $1
    FOR UPDATE SKIP LOCKED
)
UPDATE public.servicio_outbox AS o
SET intentos = o.intentos + 1,
    disponible_desde = statement_timestamp() + $2::interval
FROM pendientes
WHERE o.event_id = pendientes.event_id
RETURNING o.*;
```

- Confirmar la reserva y luego enviar. Revisar el resultado de cada entrada
  de `PutEvents`: al aceptar una, fijar `publicado_en`; ante error, fijar
  `disponible_desde` con la demora de reintento. Acotar la demora e incorporar
  variación aleatoria para evitar reintentos simultáneos. En ambos casos
  actualizar solo si coinciden `event_id`, el `intentos` devuelto por la
  reserva y `publicado_en IS NULL`. Cero filas actualizadas indica que la
  reserva ya no corresponde al trabajador.
- Al vencer una reserva sin confirmar, la fila vuelve a estar disponible.
  Si el envío fue aceptado y el trabajador cayó antes de marcarlo, puede
  reenviarse. Reutilizar el mismo `eventId` en todos los intentos y deduplicar
  efectos en los consumidores con ese identificador persistido. EventBridge
  no garantiza entrega exactamente una vez.
- El rol `servitech_app` puede leer el outbox, insertar el detalle y
  actualizar solo los metadatos de despacho. El UUID, el detalle y la
  fecha de creación quedan fuera de sus permisos de actualización.

## Prueba de registro y consulta

`scripts/test_mvp.ps1` requiere `ApiUrl` HTTPS con el stage, `CognitoIdToken`
como SecureString (obtenido por login Cognito/SRP), y datos reales autorizados:
`Cliente`, `SedeId`, `Equipo`, `Descripcion`, `NumeroSerie`, `FechaRecepcion`
(DateTimeOffset). No obtiene estado remoto ni imprime token o datos personales.
El usuario necesita el grupo Cliente y la sede debe estar activa.

Cada ejecucion crea un registro real. Comprueba 201/200/400/404, el ID y los
campos enviados. `MissingServiceId` debe ser un ID confirmado como inexistente.
No ejecutar contra PROD con datos ficticios. Un timeout puede ocurrir despues
del COMMIT: comprobar el ID antes de repetir una escritura. La persistencia,
CORS y permisos reales deben verificarse en el despliegue coordinado.

## Prueba desde navegador y CORS

Con la URL real de API integrada en el frontend y publicada:

1. Abrir `frontend_url`, iniciar sesión y abrir las herramientas del desarrollador.
2. Registrar un servicio en una sede activa y guardar el ID devuelto.
3. Consultar ese ID y comprobar que los datos coincidan.
4. Verificar POST/GET por `/api/*` con `Authorization`, sin caché de respuestas
   privadas; para evidencias comprobar el CORS de S3 desde el dominio del portal.

PowerShell no aplica las restricciones CORS del navegador: aprobar el script no
sustituye esta comprobación.

## CloudWatch Logs

En la consola AWS, seleccionar la cuenta del proyecto y `us-east-2`, abrir
CloudWatch → Logs → Log groups y buscar, con los nombres predeterminados actuales:

- `/aws/lambda/servitech-dev-registrar-servicio`
- `/aws/lambda/servitech-dev-consultar-servicio`

Cada grupo tiene retención de 7 días. Después de la prueba, revisar los streams y
las marcas de tiempo de ambas invocaciones. También se pueden seguir desde CLI:

```powershell
aws logs tail /aws/lambda/servitech-dev-registrar-servicio --since 10m --follow --profile servitech --region us-east-2
```

Terminar con `Ctrl+C` y repetir para la consulta:

```powershell
aws logs tail /aws/lambda/servitech-dev-consultar-servicio --since 10m --follow --profile servitech --region us-east-2
```

Las Lambdas actuales registran mensajes genéricos de error. No agregar al log
eventos completos, contraseñas, valores de secretos, tokens ni credenciales.
La retención no oculta información sensible: el código debe evitar emitirla.

## Criterios de aceptación

- [ ] Formato Terraform correcto y `terraform validate` aprobado con los ZIP reales.
- [ ] Plan completo revisado e infraestructura desplegada de forma coordinada.
- [ ] CloudFront abre el frontend con la URL de API real integrada.
- [ ] POST devuelve 201 y el ID generado por un INSERT real en PostgreSQL.
- [ ] GET de ese ID devuelve 200 y los mismos datos guardados.
- [ ] POST inválido devuelve 400 y GET inexistente devuelve 404.
- [ ] El navegador completa el flujo sin errores CORS.
- [ ] CloudWatch registra las ejecuciones de ambas Lambdas, con retención de 7 días.
- [ ] No hay credenciales expuestas en outputs, respuestas ni logs.

Un `terraform apply` exitoso por sí solo no completa el MVP.

## Retirada coordinada

`destroy-dev.yml` solo informa; no tiene AWS, OIDC ni comandos de destrucción.
No hay destrucción automática de PROD. Para retirar DEV, aprobar primero
snapshots/exportaciones, restauración verificada, retención de buckets/colas y
secretos, y desvinculación de integraciones. Conservar el rol/ajuste regional
de API Gateway que usa PROD: transferir su propiedad a un estado administrado
antes de retirar el propietario DEV, conservando el estado anterior respaldado.
RDS y Cognito mantienen `prevent_destroy = true` literal, Cognito mantiene
`deletion_protection = ACTIVE` y RDS exige snapshot final. Un operador debe
preparar un cambio separado, revisado y expresamente autorizado para retirar
esas protecciones solo de DEV y revisar un plan de retirada específico; nunca
usar condiciones/variables en `prevent_destroy` ni desactivar protecciones
automáticamente. Conservar también el procedimiento de transición de colas
antiguas antes de retirar sus recursos.

 
## Validación del despliegue automático de PROD

Esta sección documenta una prueba controlada del flujo automático de producción.
Al integrar un cambio de documentación en `main`, ServiTech CI valida el commit
y el workflow de despliegue ejecuta el PLAN de Terraform para el workspace
`prod`. Si las validaciones del PLAN se completan correctamente, el mismo
PLAN se aplica automáticamente. Este cambio de documentación no modifica
recursos de infraestructura.
