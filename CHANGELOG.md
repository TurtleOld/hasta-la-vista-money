# История изменений

## [2.33.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.32.0...v2.33.0) (2027-01-02)


### ✨ Новые возможности

* **budget:** add budget optimization simulator ([#1451](https://github.com/TurtleOld/hasta-la-vista-money/issues/1451)) ([9d8ee8d](https://github.com/TurtleOld/hasta-la-vista-money/commit/9d8ee8d5a56c5f45bd0c5168b42cc40ce707ffa5))
* **budget:** add category tree and monthly aggregation ([#1420](https://github.com/TurtleOld/hasta-la-vista-money/issues/1420)) ([f6abd52](https://github.com/TurtleOld/hasta-la-vista-money/commit/f6abd523e25454e6b90542319d4866e1452fb0e3))
* **budget:** add closed month summary ([#1449](https://github.com/TurtleOld/hasta-la-vista-money/issues/1449)) ([257fa1e](https://github.com/TurtleOld/hasta-la-vista-money/commit/257fa1e7b1d0863ae42dc5423d9202f61a7987dc))
* **budget:** add monthly debt repayment plans ([#1439](https://github.com/TurtleOld/hasta-la-vista-money/issues/1439)) ([1367476](https://github.com/TurtleOld/hasta-la-vista-money/commit/1367476f2c4236668858f7c9697bb03e60ec1b28))
* **budget:** add monthly matrix and trends tabs ([#1424](https://github.com/TurtleOld/hasta-la-vista-money/issues/1424)) ([06744db](https://github.com/TurtleOld/hasta-la-vista-money/commit/06744db055ca9a93b6a155dff5aa2f669584a507))
* **budget:** add monthly workspace and targeted HTMX edits ([#1421](https://github.com/TurtleOld/hasta-la-vista-money/issues/1421)) ([077d191](https://github.com/TurtleOld/hasta-la-vista-money/commit/077d1918ae126f2010ce10e4f1855247a4048904))
* **budget:** add quick monthly budget autofill ([#1425](https://github.com/TurtleOld/hasta-la-vista-money/issues/1425)) ([1cfad04](https://github.com/TurtleOld/hasta-la-vista-money/commit/1cfad048106b0ffdd017f74f8b62313a97455748))
* **budget:** compact category list and unify scope cap panel ([#1428](https://github.com/TurtleOld/hasta-la-vista-money/issues/1428)) ([d6d81e7](https://github.com/TurtleOld/hasta-la-vista-money/commit/d6d81e74c4bf6ddb08d6704aa1de88fb3077062a))
* **budget:** include recurring operations in autofill ([#1438](https://github.com/TurtleOld/hasta-la-vista-money/issues/1438)) ([b845fc6](https://github.com/TurtleOld/hasta-la-vista-money/commit/b845fc67ce5c702eae13ab2c8bcdcb3c73d89652))
* **budget:** link monthly actuals to filtered transactions ([#1448](https://github.com/TurtleOld/hasta-la-vista-money/issues/1448)) ([f4b1e0e](https://github.com/TurtleOld/hasta-la-vista-money/commit/f4b1e0eab08150501f8aeb27398e07d5ab343af5))
* **budget:** split expenses into mandatory and flexible sections ([#1436](https://github.com/TurtleOld/hasta-la-vista-money/issues/1436)) ([781e0fc](https://github.com/TurtleOld/hasta-la-vista-money/commit/781e0fc5fe945e915cd3ed5f6ff64595c05bca43))
* **budget:** unify plans and limits in budget model ([#1418](https://github.com/TurtleOld/hasta-la-vista-money/issues/1418)) ([e005e39](https://github.com/TurtleOld/hasta-la-vista-money/commit/e005e394c4fbde1a395fdc1087c23b44d4ed158c))
* **budget:** unify spending pace and daily allowance ([#1440](https://github.com/TurtleOld/hasta-la-vista-money/issues/1440)) ([62efe3c](https://github.com/TurtleOld/hasta-la-vista-money/commit/62efe3c07593a2b93db6e7de0fee965c7e7c8499))
* **users:** add family group rename in profile UI ([#1423](https://github.com/TurtleOld/hasta-la-vista-money/issues/1423)) ([dacd531](https://github.com/TurtleOld/hasta-la-vista-money/commit/dacd531b3968b66b4d8e0c840f695d1d0f4fea1e))


### 🐛 Исправления

* **budget:** improve monthly workspace styles ([#1450](https://github.com/TurtleOld/hasta-la-vista-money/issues/1450)) ([364ca18](https://github.com/TurtleOld/hasta-la-vista-money/commit/364ca182239ac65daa596c53d902ca1f8e49bdfa))
* **budget:** polish closed month summary card ([#1452](https://github.com/TurtleOld/hasta-la-vista-money/issues/1452)) ([f3a36b5](https://github.com/TurtleOld/hasta-la-vista-money/commit/f3a36b51da3ecc698d4839e6a9f7e50588b7d53d))
* **budget:** resolve wave 1 cross-cutting audit findings ([#1426](https://github.com/TurtleOld/hasta-la-vista-money/issues/1426)) ([a54654f](https://github.com/TurtleOld/hasta-la-vista-money/commit/a54654feaa7a8a87969cb298edf46e3c528ef7bb))
* **budget:** resolve Wave 2 audit follow-ups ([#1441](https://github.com/TurtleOld/hasta-la-vista-money/issues/1441)) ([2feb7ba](https://github.com/TurtleOld/hasta-la-vista-money/commit/2feb7ba94d81ffd77dd15d93ea9361e7aff1e20c))
* **finance_account:** compute hero family balance across family scope ([#1422](https://github.com/TurtleOld/hasta-la-vista-money/issues/1422)) ([9f85603](https://github.com/TurtleOld/hasta-la-vista-money/commit/9f8560301346feecd46e97e3f292033ee713331d))
* **transactions:** allow changing category parents inline ([#1437](https://github.com/TurtleOld/hasta-la-vista-money/issues/1437)) ([66f37af](https://github.com/TurtleOld/hasta-la-vista-money/commit/66f37afd252b3c35041c998fd45215b99c950b38))
* **transactions:** display hierarchical category choices ([#1435](https://github.com/TurtleOld/hasta-la-vista-money/issues/1435)) ([2a0809e](https://github.com/TurtleOld/hasta-la-vista-money/commit/2a0809eef55174943f13fee74f76ffe95054a0e1))


### ⚡ Производительность

* **tests:** migrate setUp to setUpTestData in deposits, receipts, notifications, recurring and budget ([#1444](https://github.com/TurtleOld/hasta-la-vista-money/issues/1444)) ([0e8e18d](https://github.com/TurtleOld/hasta-la-vista-money/commit/0e8e18d420e8cd1448de1077be5d30b3fdd50593))
* **tests:** migrate setUp to setUpTestData in users and finance_account ([#1442](https://github.com/TurtleOld/hasta-la-vista-money/issues/1442)) ([22d1c4d](https://github.com/TurtleOld/hasta-la-vista-money/commit/22d1c4da6255228ab9609f477edd4e756ab977e4))

## [2.32.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.31.2...v2.32.0) (2026-12-30)


### ✨ Новые возможности

* **auth:** track API JWT sessions and revoke access tokens immediately ([#1406](https://github.com/TurtleOld/hasta-la-vista-money/issues/1406)) ([383e19a](https://github.com/TurtleOld/hasta-la-vista-money/commit/383e19a3b4a146c87c6f4d42d719d448ae96f0aa))
* **notifications:** add inline session revoke button to Telegram login alerts ([#1407](https://github.com/TurtleOld/hasta-la-vista-money/issues/1407)) ([ee54845](https://github.com/TurtleOld/hasta-la-vista-money/commit/ee54845161e5b9de6855616bc33728ca32a3067e))
* **notifications:** add new login alerts for web and Telegram ([#1405](https://github.com/TurtleOld/hasta-la-vista-money/issues/1405)) ([5f3172c](https://github.com/TurtleOld/hasta-la-vista-money/commit/5f3172cae6d9dec80e6a5e858641a2726b344882))
* **users:** manage active web sessions ([#1403](https://github.com/TurtleOld/hasta-la-vista-money/issues/1403)) ([a923523](https://github.com/TurtleOld/hasta-la-vista-money/commit/a923523a6e370d3b97a20752e5c3963f98e4b86d))


### 🐛 Исправления

* **receipts:** distinguish pending FNS receipt from outage ([#1408](https://github.com/TurtleOld/hasta-la-vista-money/issues/1408)) ([bd1067d](https://github.com/TurtleOld/hasta-la-vista-money/commit/bd1067d2472bc3c4f3ab359a9958f11640a6d0d4))
* **users:** harden password reset and change session handling ([#1409](https://github.com/TurtleOld/hasta-la-vista-money/issues/1409)) ([fd72dc7](https://github.com/TurtleOld/hasta-la-vista-money/commit/fd72dc7e01f7b50bd368c7390cb808e7bb18e56a))


### 📚 Документация

* **sessions:** add glossary and ADR-0021 for active sessions ([#1402](https://github.com/TurtleOld/hasta-la-vista-money/issues/1402)) ([48b6ea0](https://github.com/TurtleOld/hasta-la-vista-money/commit/48b6ea00187f58e184df82a23bb5403e0ae028c3))

## [2.31.2](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.31.1...v2.31.2) (2026-12-29)


### 🐛 Исправления

* **ui:** restore mobile menu on statistics and fix mobile layout ([#1395](https://github.com/TurtleOld/hasta-la-vista-money/issues/1395)) ([43cc4a0](https://github.com/TurtleOld/hasta-la-vista-money/commit/43cc4a0f8835f5f72ddf75a8b5f48821a9d348c2))

## [2.31.1](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.31.0...v2.31.1) (2026-12-27)


### 🐛 Исправления

* **finance_account:** pre-check statement markup rows with matched category ([#1390](https://github.com/TurtleOld/hasta-la-vista-money/issues/1390)) ([f400f4f](https://github.com/TurtleOld/hasta-la-vista-money/commit/f400f4f23f4646c9bfd133882095765efcdfab5a))
* **notifications:** add optional TELEGRAM_WEBHOOK_URL setting ([b3df81c](https://github.com/TurtleOld/hasta-la-vista-money/commit/b3df81c2c4ab88d8deb39cd1e020970a6b0ad196))
* **notifications:** remember last receipt account in Telegram ([#1389](https://github.com/TurtleOld/hasta-la-vista-money/issues/1389)) ([fdac468](https://github.com/TurtleOld/hasta-la-vista-money/commit/fdac468a1309fb0e7f8a4f9d5a109d93828de318))
* **notifications:** use PRG redirect for Telegram link and webhook status views ([#1388](https://github.com/TurtleOld/hasta-la-vista-money/issues/1388)) ([59c329f](https://github.com/TurtleOld/hasta-la-vista-money/commit/59c329f93461de27e0efcceb4d0210fb184ab5ea))
* **users:** align Telegram admin webhook buttons in profile ([#1384](https://github.com/TurtleOld/hasta-la-vista-money/issues/1384)) ([af91c00](https://github.com/TurtleOld/hasta-la-vista-money/commit/af91c0069fe5b90fada1ac75aede17de3e513ec8))
* **users:** deduplicate overlapping statement rows linked to receipts and transfers ([#1391](https://github.com/TurtleOld/hasta-la-vista-money/issues/1391)) ([fca974d](https://github.com/TurtleOld/hasta-la-vista-money/commit/fca974ddf1eb7521bf3e668f774edf1ed65cdf5f))
* **users:** polish notifications settings layout and controls in profile ([#1392](https://github.com/TurtleOld/hasta-la-vista-money/issues/1392)) ([f79fd51](https://github.com/TurtleOld/hasta-la-vista-money/commit/f79fd51a532e8d47a33bdd9b2df3d755f9d899ec))
* **users:** restore checked state styling for checkboxes in profile ([#1387](https://github.com/TurtleOld/hasta-la-vista-money/issues/1387)) ([576c292](https://github.com/TurtleOld/hasta-la-vista-money/commit/576c2928dbba534260663a00c4a1540b52daaba5))

## [2.31.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.30.1...v2.31.0) (2026-12-27)


### ✨ Новые возможности

* **notifications:** add optional Telegram family group chat ([#1382](https://github.com/TurtleOld/hasta-la-vista-money/issues/1382)) ([73c9292](https://github.com/TurtleOld/hasta-la-vista-money/commit/73c92928ceac088cd3c9f7c5ec2bf303469aaf64))
* **notifications:** add read-only telegram bot commands ([#1376](https://github.com/TurtleOld/hasta-la-vista-money/issues/1376)) ([9cad299](https://github.com/TurtleOld/hasta-la-vista-money/commit/9cad299e01c0cc4c03e909b4a62be836b758ed3e))
* **notifications:** add Telegram quick text entry and inline actions ([#1378](https://github.com/TurtleOld/hasta-la-vista-money/issues/1378)) ([6e4fd60](https://github.com/TurtleOld/hasta-la-vista-money/commit/6e4fd607b55319d279a5ee5b07b5f3cd7aebd0c3))
* **notifications:** add Telegram receipt QR photo upload ([#1379](https://github.com/TurtleOld/hasta-la-vista-money/issues/1379)) ([fe76d27](https://github.com/TurtleOld/hasta-la-vista-money/commit/fe76d27a8e701f151f59f05003504f064106550a))
* **notifications:** add TELEGRAM_PROXY_URL support for Telegram API ([#1380](https://github.com/TurtleOld/hasta-la-vista-money/issues/1380)) ([342fb60](https://github.com/TurtleOld/hasta-la-vista-money/commit/342fb60705f138315148326a5f91800efe5c3c6d))
* **users:** add Telegram password reset delivery channel ([#1381](https://github.com/TurtleOld/hasta-la-vista-money/issues/1381)) ([3ef2782](https://github.com/TurtleOld/hasta-la-vista-money/commit/3ef278271f96cd1b1225655fb3ee064fdf183786))


### 🐛 Исправления

* **notifications:** address pre-release Telegram epic audit findings ([#1383](https://github.com/TurtleOld/hasta-la-vista-money/issues/1383)) ([61f973a](https://github.com/TurtleOld/hasta-la-vista-money/commit/61f973a7e271361fa7ab618d7745c20c3562492d))


### 📚 Документация

* **adr:** add ADR-0020 for Playwright online bank sync and update CONTEXT.md ([#1373](https://github.com/TurtleOld/hasta-la-vista-money/issues/1373)) ([66e4101](https://github.com/TurtleOld/hasta-la-vista-money/commit/66e4101c3b9671f76cfd6f390e394f39dd3773e2))

## [2.30.1](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.30.0...v2.30.1) (2026-12-26)


### 🐛 Исправления

* **receipts:** decode faded and over-inked thermal QR codes ([#1374](https://github.com/TurtleOld/hasta-la-vista-money/issues/1374)) ([72e26ac](https://github.com/TurtleOld/hasta-la-vista-money/commit/72e26acba44e39849cbf521d5908db8b399e48d9))

## [2.30.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.29.0...v2.30.0) (2026-12-20)


### ✨ Новые возможности

* **dashboard:** remove disclaimer and add default starter widgets ([#1334](https://github.com/TurtleOld/hasta-la-vista-money/issues/1334)) ([6825613](https://github.com/TurtleOld/hasta-la-vista-money/commit/682561356f7ede15af5fdd327bafa6714485c0bc))
* **finance_account:** add local merchant categorization service with pg_trgm ([#1318](https://github.com/TurtleOld/hasta-la-vista-money/issues/1318)) ([a8b02ff](https://github.com/TurtleOld/hasta-la-vista-money/commit/a8b02ff13778b2575c5307926e1587094da52854))
* **finance_account:** add merchant rules management in categories and TransactionUpdateView ([#1321](https://github.com/TurtleOld/hasta-la-vista-money/issues/1321)) ([fcfd246](https://github.com/TurtleOld/hasta-la-vista-money/commit/fcfd246430c46b144729aead7173a2932713f10b))
* **finance_account:** add month pulse to accounts dashboard ([#1354](https://github.com/TurtleOld/hasta-la-vista-money/issues/1354)) ([40761a5](https://github.com/TurtleOld/hasta-la-vista-money/commit/40761a571a242bcff0f2814b3520491b788f773d))
* **finance_account:** add transparent category suggestions and memory policy to statement markup ([#1320](https://github.com/TurtleOld/hasta-la-vista-money/issues/1320)) ([9b921e4](https://github.com/TurtleOld/hasta-la-vista-money/commit/9b921e4d6acf35e0daee054576d122516dd11395))
* **finance_account:** group accounts on the dashboard ([#1355](https://github.com/TurtleOld/hasta-la-vista-money/issues/1355)) ([8e4f371](https://github.com/TurtleOld/hasta-la-vista-money/commit/8e4f371da58732e59348e44c10ff415893793e80))
* **finance_account:** show account balance and currency and add transfer tab ([#1333](https://github.com/TurtleOld/hasta-la-vista-money/issues/1333)) ([ccfcad3](https://github.com/TurtleOld/hasta-la-vista-money/commit/ccfcad3ade8c462b0a93f487f68f399783e4ec31))
* **finance_account:** show credit debt and upcoming payments ([#1353](https://github.com/TurtleOld/hasta-la-vista-money/issues/1353)) ([f1b0a1d](https://github.com/TurtleOld/hasta-la-vista-money/commit/f1b0a1d44db49170c14cc125e18eb582d6e7e1b4))
* **finance_account:** unify merchant key normalization and sberbank row b extraction ([#1316](https://github.com/TurtleOld/hasta-la-vista-money/issues/1316)) ([c04ae8d](https://github.com/TurtleOld/hasta-la-vista-money/commit/c04ae8d4ac5f42f9b1c809e1f2b3061cb2d0c9ea))
* **notifications:** add budget and anomaly monitoring rules ([#1345](https://github.com/TurtleOld/hasta-la-vista-money/issues/1345)) ([d5dd4c4](https://github.com/TurtleOld/hasta-la-vista-money/commit/d5dd4c4ded2a8a9dfc5e23099411f66011d40ccf))
* **notifications:** add email delivery and scheduled digests ([#1346](https://github.com/TurtleOld/hasta-la-vista-money/issues/1346)) ([181b7d8](https://github.com/TurtleOld/hasta-la-vista-money/commit/181b7d8181777fcb8fda85667d72105e5f26963c))
* **notifications:** add notification center and preferences ([#1343](https://github.com/TurtleOld/hasta-la-vista-money/issues/1343)) ([0bf1fa6](https://github.com/TurtleOld/hasta-la-vista-money/commit/0bf1fa6ca64975c70b172263469c4aa1ae797675))
* **notifications:** add telegram bot delivery ([#1347](https://github.com/TurtleOld/hasta-la-vista-money/issues/1347)) ([dbc115a](https://github.com/TurtleOld/hasta-la-vista-money/commit/dbc115ad5c3cc7777a2b387e438952c764c2700f))
* **notifications:** evaluate obligations and cashflow risk ([#1344](https://github.com/TurtleOld/hasta-la-vista-money/issues/1344)) ([3c4e26b](https://github.com/TurtleOld/hasta-la-vista-money/commit/3c4e26b20e0bac56557bfa0f05d9e8d7d8d254ef))
* **notifications:** manage telegram webhook from profile ([#1348](https://github.com/TurtleOld/hasta-la-vista-money/issues/1348)) ([7d71f14](https://github.com/TurtleOld/hasta-la-vista-money/commit/7d71f14ce1dbb58bf203649b4c7cfc57d9313fdc))
* **users:** add email password reset with axes protection and extensible delivery channels ([#1335](https://github.com/TurtleOld/hasta-la-vista-money/issues/1335)) ([350a707](https://github.com/TurtleOld/hasta-la-vista-money/commit/350a707e6d55eabee41f2ac89a776b412738f1c9))
* **users:** replace multiselect filters with chip dropdown and fix back navigation on detailed statistics ([#1336](https://github.com/TurtleOld/hasta-la-vista-money/issues/1336)) ([1b9f113](https://github.com/TurtleOld/hasta-la-vista-money/commit/1b9f11318802e5b1545f3ee87e818ed79996db74))


### 🐛 Исправления

* **finance_account:** harden merchant rule migration, transfer detection, and rule updates ([#1322](https://github.com/TurtleOld/hasta-la-vista-money/issues/1322)) ([1600d7d](https://github.com/TurtleOld/hasta-la-vista-money/commit/1600d7d7cbdfee50c9c610ae40be3eb2856ef142))
* **notifications:** harden delivery and authorization ([#1349](https://github.com/TurtleOld/hasta-la-vista-money/issues/1349)) ([5687c6d](https://github.com/TurtleOld/hasta-la-vista-money/commit/5687c6d0c38b5ef61dd1cb4ca7ad8eac5de65f09))
* **ui:** show budget link in mobile menu for all authenticated users ([#1331](https://github.com/TurtleOld/hasta-la-vista-money/issues/1331)) ([2892c06](https://github.com/TurtleOld/hasta-la-vista-money/commit/2892c06227ffe4c5672bcf8e1f5d1e13c8cbfb14))
* **users:** restore family group management in profile ([#1332](https://github.com/TurtleOld/hasta-la-vista-money/issues/1332)) ([f8ea152](https://github.com/TurtleOld/hasta-la-vista-money/commit/f8ea152b417dd858f842532f2b3d94b508b30385))


### ♻️ Рефакторинг

* **finance_account:** remove statement LLM classifier and route broad rules to markup ([#1319](https://github.com/TurtleOld/hasta-la-vista-money/issues/1319)) ([b531c0a](https://github.com/TurtleOld/hasta-la-vista-money/commit/b531c0a4717755381331634a5315ce23ae48612d))

## [2.29.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.28.1...v2.29.0) (2026-12-12)


### ✨ Новые возможности

* **core:** add russian production calendar ([#1299](https://github.com/TurtleOld/hasta-la-vista-money/issues/1299)) ([7e5d134](https://github.com/TurtleOld/hasta-la-vista-money/commit/7e5d134464e1ffee04a819d1696b863f6c032434))
* **recurring:** add planned operation actions and linking ([#1302](https://github.com/TurtleOld/hasta-la-vista-money/issues/1302)) ([96642f1](https://github.com/TurtleOld/hasta-la-vista-money/commit/96642f1c3cdab4e1dbdfb64e82e2532c9fa95e59))
* **recurring:** add recurring schedules to finances ([#1301](https://github.com/TurtleOld/hasta-la-vista-money/issues/1301)) ([2814f87](https://github.com/TurtleOld/hasta-la-vista-money/commit/2814f87fe6fa7cad825253444d29ebc864775231))
* **recurring:** add schedule lifecycle management ([#1303](https://github.com/TurtleOld/hasta-la-vista-money/issues/1303)) ([4060d9c](https://github.com/TurtleOld/hasta-la-vista-money/commit/4060d9c4bfd27708275a633943a2689c9e951781))
* **recurring:** match planned operations to bank statements ([#1306](https://github.com/TurtleOld/hasta-la-vista-money/issues/1306)) ([d632837](https://github.com/TurtleOld/hasta-la-vista-money/commit/d6328373793d6d0e7b07b36bfa4af2715ec27707))
* **recurring:** polish list layout and add search filters ([#1308](https://github.com/TurtleOld/hasta-la-vista-money/issues/1308)) ([4b475cb](https://github.com/TurtleOld/hasta-la-vista-money/commit/4b475cbbc381d83f18cfe2a31168b8f67ae34b53))
* **recurring:** show planned operations in payment calendar ([#1304](https://github.com/TurtleOld/hasta-la-vista-money/issues/1304)) ([e7f58f1](https://github.com/TurtleOld/hasta-la-vista-money/commit/e7f58f1409c796983acc08e69e05a3bbcff8e4b3))
* **recurring:** suggest matches and link planned operations ([#1305](https://github.com/TurtleOld/hasta-la-vista-money/issues/1305)) ([64a23d9](https://github.com/TurtleOld/hasta-la-vista-money/commit/64a23d9568c1ecbf403384522941447f99ad3f40))


### 🐛 Исправления

* **recurring:** address audit findings for recurring operations ([#1307](https://github.com/TurtleOld/hasta-la-vista-money/issues/1307)) ([2234973](https://github.com/TurtleOld/hasta-la-vista-money/commit/22349733f862500f7078e980d1868e8b2bf941cb))


### 📚 Документация

* **agents:** document comments, i18n, money formatting, HTMX, and DB lock rules ([#1309](https://github.com/TurtleOld/hasta-la-vista-money/issues/1309)) ([d5019c8](https://github.com/TurtleOld/hasta-la-vista-money/commit/d5019c82f53afa67b2726b1d7a71b45091e8ce99))

## [2.28.1](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.28.0...v2.28.1) (2026-12-08)


### 🐛 Исправления

* **finance_account:** keep deferred statement duplicates open ([#1288](https://github.com/TurtleOld/hasta-la-vista-money/issues/1288)) ([d3fe5f3](https://github.com/TurtleOld/hasta-la-vista-money/commit/d3fe5f3b1590d1a06fa4fb63697502563755c00a))
* **finance_account:** require exact amount for manual statement links ([#1286](https://github.com/TurtleOld/hasta-la-vista-money/issues/1286)) ([788c94a](https://github.com/TurtleOld/hasta-la-vista-money/commit/788c94aae73d3f2777e19d9b0ca87f1d7837a798))
* **users:** clarify accounting control caveats and balance checks ([#1289](https://github.com/TurtleOld/hasta-la-vista-money/issues/1289)) ([e2f1750](https://github.com/TurtleOld/hasta-la-vista-money/commit/e2f1750700b34780969a15227141d91ee5b96fcf))
* **users:** require manual markup for rosdorbank cancellations ([#1287](https://github.com/TurtleOld/hasta-la-vista-money/issues/1287)) ([31438f5](https://github.com/TurtleOld/hasta-la-vista-money/commit/31438f51f473c1f291caed434339796f814b8369))

## [2.28.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.27.1...v2.28.0) (2026-12-06)


### ✨ Новые возможности

* **deposits:** record transfer logs for all internal principal movements ([#1276](https://github.com/TurtleOld/hasta-la-vista-money/issues/1276)) ([8549720](https://github.com/TurtleOld/hasta-la-vista-money/commit/854972089fe1e856828bb6bec010eb780daf4c3e))
* **finance_account:** make quick-amount chips additive with reset button ([#1283](https://github.com/TurtleOld/hasta-la-vista-money/issues/1283)) ([b7d38ef](https://github.com/TurtleOld/hasta-la-vista-money/commit/b7d38ef8e80887d80840a43184fbf4cc3790fe44))
* **finance_account:** move archived accounts and closed deposits to collapsible archive block ([#1278](https://github.com/TurtleOld/hasta-la-vista-money/issues/1278)) ([26986d0](https://github.com/TurtleOld/hasta-la-vista-money/commit/26986d07994879289fe1535ddc1b1fcc01870130))
* **forms:** format thousands separator in decimal inputs ([#1280](https://github.com/TurtleOld/hasta-la-vista-money/issues/1280)) ([e9f9675](https://github.com/TurtleOld/hasta-la-vista-money/commit/e9f96757250c5f8f137d5199eb8ba38eb13653ab))
* **forms:** normalize decimal separators and spaces in amount inputs ([#1274](https://github.com/TurtleOld/hasta-la-vista-money/issues/1274)) ([cff0667](https://github.com/TurtleOld/hasta-la-vista-money/commit/cff066765db3c7dbe4afb009b718231cf8d02541))
* **receipts:** add reclassify_receipt_products management command ([#1279](https://github.com/TurtleOld/hasta-la-vista-money/issues/1279)) ([4f8f0b9](https://github.com/TurtleOld/hasta-la-vista-money/commit/4f8f0b91418b23292f15450d91405349dc71a103))


### 🐛 Исправления

* **bank_statements:** extract balance currency/period and add context to reconciliation links ([#1281](https://github.com/TurtleOld/hasta-la-vista-money/issues/1281)) ([3fd5d8e](https://github.com/TurtleOld/hasta-la-vista-money/commit/3fd5d8eab0d3ef19637c91a97964f24a31fa933e))
* **bank_statements:** refresh reconciliation candidates dynamically and add manual link flow ([#1277](https://github.com/TurtleOld/hasta-la-vista-money/issues/1277)) ([5144875](https://github.com/TurtleOld/hasta-la-vista-money/commit/51448759f1c572dd366e047045f950860bc0fafd))
* **templates:** remove all Django template comments and add guard test ([#1273](https://github.com/TurtleOld/hasta-la-vista-money/issues/1273)) ([e602584](https://github.com/TurtleOld/hasta-la-vista-money/commit/e602584f7182a17657c3f6170f91e50ee5ad51d1))

## [2.27.1](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.27.0...v2.27.1) (2026-12-05)


### 🐛 Исправления

* **deposits:** ensure new deposits debit the selected account ([#1263](https://github.com/TurtleOld/hasta-la-vista-money/issues/1263)) ([ab83155](https://github.com/TurtleOld/hasta-la-vista-money/commit/ab83155b2f1c59b31fd93657e8bea99844960c57))

## [2.27.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.26.1...v2.27.0) (2026-12-05)


### ✨ Новые возможности

* **deposits:** redesign deposit creation form, detail page, and list UI ([#1237](https://github.com/TurtleOld/hasta-la-vista-money/issues/1237)) ([c22d560](https://github.com/TurtleOld/hasta-la-vista-money/commit/c22d56037660543fff271e61895a079224b35c70))
* **deposits:** simplify RU deposit forms, add hints, and allow manual forecast edit ([#1235](https://github.com/TurtleOld/hasta-la-vista-money/issues/1235)) ([a47dc63](https://github.com/TurtleOld/hasta-la-vista-money/commit/a47dc63370787c56cd5f40788086ae14bfb0e975))
* **deposits:** support calendar-month payouts, next-day top-ups, and forecast skip ([#1241](https://github.com/TurtleOld/hasta-la-vista-money/issues/1241)) ([8fb3011](https://github.com/TurtleOld/hasta-la-vista-money/commit/8fb301194a250b8771b87804428b65567e7c2281))
* **finance_account:** add already-recorded checkbox and bulk duplicate close to statement markup ([#1260](https://github.com/TurtleOld/hasta-la-vista-money/issues/1260)) ([feab85e](https://github.com/TurtleOld/hasta-la-vista-money/commit/feab85e17cb28a2d2c57f7f278cb081b2a016ef5))
* **receipts:** add base receipt analytics screen ([#1249](https://github.com/TurtleOld/hasta-la-vista-money/issues/1249)) ([f7a4713](https://github.com/TurtleOld/hasta-la-vista-money/commit/f7a4713cecdaefe454cab512ac61fb3a863510ce))
* **receipts:** add category drill-down to receipt analytics ([#1250](https://github.com/TurtleOld/hasta-la-vista-money/issues/1250)) ([e0e54e5](https://github.com/TurtleOld/hasta-la-vista-money/commit/e0e54e56d902753788b978b8b4dca5a69a2e82c0))
* **receipts:** add monthly category spend dynamics to receipt analytics ([#1251](https://github.com/TurtleOld/hasta-la-vista-money/issues/1251)) ([eb54c6b](https://github.com/TurtleOld/hasta-la-vista-money/commit/eb54c6b3e3b6223dcd4479aec086298cc4d62d93))
* **receipts:** add top sellers, top products and frequent items blocks ([#1253](https://github.com/TurtleOld/hasta-la-vista-money/issues/1253)) ([55191e6](https://github.com/TurtleOld/hasta-la-vista-money/commit/55191e6f45fb34b273f8fd5f0dafbdb11d941e6c))
* **receipts:** switch navigation to receipt analytics and clean up detailed statistics ([#1254](https://github.com/TurtleOld/hasta-la-vista-money/issues/1254)) ([aad1a22](https://github.com/TurtleOld/hasta-la-vista-money/commit/aad1a22a9082e6b8c90363183cac5c746276277c))


### 🐛 Исправления

* **deposits:** fix interest forecast calculation, payout duplicates, and form bugs ([#1234](https://github.com/TurtleOld/hasta-la-vista-money/issues/1234)) ([88f3806](https://github.com/TurtleOld/hasta-la-vista-money/commit/88f38066e2edfa709e03d388a37f9f84a09973fb))
* **receipts:** polish receipt analytics UI/UX and filter panel ([#1255](https://github.com/TurtleOld/hasta-la-vista-money/issues/1255)) ([592f2fe](https://github.com/TurtleOld/hasta-la-vista-money/commit/592f2fe57f55eb10840bbf475c04971bbdc969e1))
* **ui:** update site tour routes, selectors, visibility, and i18n ([#1261](https://github.com/TurtleOld/hasta-la-vista-money/issues/1261)) ([9debd23](https://github.com/TurtleOld/hasta-la-vista-money/commit/9debd2354ba9ce8d211bf38085722022fc0ff1d0))
* **users:** preserve RosDorBank rows sharing a document number ([#1230](https://github.com/TurtleOld/hasta-la-vista-money/issues/1230)) ([67f3e8f](https://github.com/TurtleOld/hasta-la-vista-money/commit/67f3e8f20c5ff26462a6aeb8fba1b0df083e3cbe))


### 📚 Документация

* **receipts:** add receipts analytics glossary and switch tracker to github issues ([#1248](https://github.com/TurtleOld/hasta-la-vista-money/issues/1248)) ([9fb3dbb](https://github.com/TurtleOld/hasta-la-vista-money/commit/9fb3dbb4191d2ee62225f767edde929a1da92836))

## [2.26.1](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.26.0...v2.26.1) (2026-11-29)


### 🐛 Исправления

* **finance_account:** restore statement reconciliation styles, control icon, and audit chips ([#1228](https://github.com/TurtleOld/hasta-la-vista-money/issues/1228)) ([af752da](https://github.com/TurtleOld/hasta-la-vista-money/commit/af752da179aad287482e7441884f1b4c1934666b))

## [2.26.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.25.0...v2.26.0) (2026-11-29)


### ✨ Новые возможности

* **finance_account:** add accounting control coverage entry ([#1181](https://github.com/TurtleOld/hasta-la-vista-money/issues/1181)) ([8438668](https://github.com/TurtleOld/hasta-la-vista-money/commit/84386688c2633443101ca070e9e0305bf6c226d0))
* **finance_account:** add statement row exclusion lifecycle ([#1180](https://github.com/TurtleOld/hasta-la-vista-money/issues/1180)) ([05d477a](https://github.com/TurtleOld/hasta-la-vista-money/commit/05d477a530e5657ab308134113b2b801b5eb1e0c))
* **finance_account:** complete legacy statement compatibility rollout ([#1190](https://github.com/TurtleOld/hasta-la-vista-money/issues/1190)) ([2bfab55](https://github.com/TurtleOld/hasta-la-vista-money/commit/2bfab55f5627dcb88a6f73ee92e1e592094c4f68))
* **finance_account:** complete sberbank statement lifecycle ([#1185](https://github.com/TurtleOld/hasta-la-vista-money/issues/1185)) ([421cdd6](https://github.com/TurtleOld/hasta-la-vista-money/commit/421cdd602c5cd06d1c846cee9c20d8fe14e0b828))
* **finance_account:** configure statement retention and scrub audit copies ([#1189](https://github.com/TurtleOld/hasta-la-vista-money/issues/1189)) ([fefe4dd](https://github.com/TurtleOld/hasta-la-vista-money/commit/fefe4dd016a01e61461b8c186aa67bf857d05040))
* **finance_account:** preserve ozon unknown operations and transfers ([#1186](https://github.com/TurtleOld/hasta-la-vista-money/issues/1186)) ([0be5f38](https://github.com/TurtleOld/hasta-la-vista-money/commit/0be5f38f3eaede111bb0dff8d5d0678a6012add0))
* **finance_account:** simplify accounting control layout and add user hints ([#1226](https://github.com/TurtleOld/hasta-la-vista-money/issues/1226)) ([8eda2d1](https://github.com/TurtleOld/hasta-la-vista-money/commit/8eda2d1cf5484ba1d84391469731ed991e34e4d0))
* **finance_account:** trace generic statement rows without bank identity ([#1187](https://github.com/TurtleOld/hasta-la-vista-money/issues/1187)) ([442f117](https://github.com/TurtleOld/hasta-la-vista-money/commit/442f1172b196eb194d55de73766b3f7aef908c24))
* **finance_account:** trace raiffeisen statement rows ([#1184](https://github.com/TurtleOld/hasta-la-vista-money/issues/1184)) ([d7d1bff](https://github.com/TurtleOld/hasta-la-vista-money/commit/d7d1bff77ade222f4ff2624870fad24dc36ff03d))
* **finance_account:** verify statement balances and explanations ([#1183](https://github.com/TurtleOld/hasta-la-vista-money/issues/1183)) ([e29e2b5](https://github.com/TurtleOld/hasta-la-vista-money/commit/e29e2b5459011fdd216085fa93826b67d1013552))
* **finance_account:** verify statement identity and atomic links ([#1182](https://github.com/TurtleOld/hasta-la-vista-money/issues/1182)) ([a55e1f0](https://github.com/TurtleOld/hasta-la-vista-money/commit/a55e1f0dc9d177c9e3250d1e3c42de4ef4521c4c))


### 🐛 Исправления

* **finance_account:** allow revoking manual period coverage ([#1216](https://github.com/TurtleOld/hasta-la-vista-money/issues/1216)) ([2271775](https://github.com/TurtleOld/hasta-la-vista-money/commit/227177571651ebd225198fe663eba3300125e1eb))
* **finance_account:** allow settled statement expenses above balance ([#1212](https://github.com/TurtleOld/hasta-la-vista-money/issues/1212)) ([c55ae40](https://github.com/TurtleOld/hasta-la-vista-money/commit/c55ae40869f67ad41f26253a6d8ad81da1692d32))
* **finance_account:** clear statement movement bank reference on retention ([#1207](https://github.com/TurtleOld/hasta-la-vista-money/issues/1207)) ([deed58e](https://github.com/TurtleOld/hasta-la-vista-money/commit/deed58e23b652d378fad8a445d38e5d4e4b03657))
* **finance_account:** count duplicate statement rows in control summary ([#1193](https://github.com/TurtleOld/hasta-la-vista-money/issues/1193)) ([d144677](https://github.com/TurtleOld/hasta-la-vista-money/commit/d14467743f580b3a1e7681942bdf0c1e06bc9409))
* **finance_account:** enforce statement run ownership before coverage ([#1203](https://github.com/TurtleOld/hasta-la-vista-money/issues/1203)) ([5d606d7](https://github.com/TurtleOld/hasta-la-vista-money/commit/5d606d77d53d9e9a7f8a0d3583b6bb8e6dbed0eb))
* **finance_account:** fix accounting control balance UI and upload status ([#1223](https://github.com/TurtleOld/hasta-la-vista-money/issues/1223)) ([997b45c](https://github.com/TurtleOld/hasta-la-vista-money/commit/997b45c1b0c767b97c92cd881e59330d708c5b38))
* **finance_account:** harden statement reconciliation and repayment linking ([#1219](https://github.com/TurtleOld/hasta-la-vista-money/issues/1219)) ([00cfb61](https://github.com/TurtleOld/hasta-la-vista-money/commit/00cfb6147da751f6edc2c12cfa118f7e175f8e48))
* **finance_account:** keep confirmed recheck date and bank time ([#1206](https://github.com/TurtleOld/hasta-la-vista-money/issues/1206)) ([1ada850](https://github.com/TurtleOld/hasta-la-vista-money/commit/1ada850fafc54df5ceacd1e5338fbd35e35555da))
* **finance_account:** mark matched statement checks stale on date change ([#1197](https://github.com/TurtleOld/hasta-la-vista-money/issues/1197)) ([3dfdcb1](https://github.com/TurtleOld/hasta-la-vista-money/commit/3dfdcb1ff219401294cd9986fbaea58621eebfbd))
* **finance_account:** preserve statement decision history ([#1215](https://github.com/TurtleOld/hasta-la-vista-money/issues/1215)) ([e678b63](https://github.com/TurtleOld/hasta-la-vista-money/commit/e678b63c943e7a5ec7292a377db8e42357cbbc2e))
* **finance_account:** preserve unparsed ozon statement fragments ([#1194](https://github.com/TurtleOld/hasta-la-vista-money/issues/1194)) ([474e68f](https://github.com/TurtleOld/hasta-la-vista-money/commit/474e68f40e1e26016c621f9254572c4a92620ab1))
* **finance_account:** preserve weak cross-file statement observations ([#1191](https://github.com/TurtleOld/hasta-la-vista-money/issues/1191)) ([4d467d3](https://github.com/TurtleOld/hasta-la-vista-money/commit/4d467d345dd9bf0f5379da52d569dde7d84108cf))
* **finance_account:** reopen expired statement rows on replay ([#1192](https://github.com/TurtleOld/hasta-la-vista-money/issues/1192)) ([6961dd3](https://github.com/TurtleOld/hasta-la-vista-money/commit/6961dd398b7ffced44c70137fbc45fba9cf5b486))
* **finance_account:** require parsed rows for statement coverage ([#1196](https://github.com/TurtleOld/hasta-la-vista-money/issues/1196)) ([51e12f9](https://github.com/TurtleOld/hasta-la-vista-money/commit/51e12f91cee305856ee37106aecb1ae1c736a36f))
* **finance_account:** retain statement balance discrepancy on failed recheck ([#1199](https://github.com/TurtleOld/hasta-la-vista-money/issues/1199)) ([7091591](https://github.com/TurtleOld/hasta-la-vista-money/commit/70915919345d8dccff1b2dac07e28a11a88db6e8))
* **finance_account:** select statements by effective upload period ([#1209](https://github.com/TurtleOld/hasta-la-vista-money/issues/1209)) ([eb74b43](https://github.com/TurtleOld/hasta-la-vista-money/commit/eb74b43c6bcfd503d2089e12c78df057ed51d348))
* **finance_account:** streamline accounting control and statement history ([#1211](https://github.com/TurtleOld/hasta-la-vista-money/issues/1211)) ([b93c685](https://github.com/TurtleOld/hasta-la-vista-money/commit/b93c6859b94b99035ca9c3eaa2369c94bded38f5))
* **finance_account:** sync statement status with row decisions ([#1213](https://github.com/TurtleOld/hasta-la-vista-money/issues/1213)) ([f56383a](https://github.com/TurtleOld/hasta-la-vista-money/commit/f56383a11b36c976f95fa22990c4d859a816689b))
* **finance_account:** unify statement balance lock order and checks ([#1222](https://github.com/TurtleOld/hasta-la-vista-money/issues/1222)) ([2f6d2c1](https://github.com/TurtleOld/hasta-la-vista-money/commit/2f6d2c13ffa2539773bb8b7752e1b2476fcf6e96))
* **finance_account:** unify statement completion rules ([#1208](https://github.com/TurtleOld/hasta-la-vista-money/issues/1208)) ([317a132](https://github.com/TurtleOld/hasta-la-vista-money/commit/317a132b850bb1d3d12599259ecdaed4bae811c7))
* **finance_account:** verify balance after statement reconciliation ([#1214](https://github.com/TurtleOld/hasta-la-vista-money/issues/1214)) ([b7d1d66](https://github.com/TurtleOld/hasta-la-vista-money/commit/b7d1d665f2c9229f922c30d94c2d8fe584406e79))
* **finance_account:** verify statement bank before account binding ([#1204](https://github.com/TurtleOld/hasta-la-vista-money/issues/1204)) ([6207880](https://github.com/TurtleOld/hasta-la-vista-money/commit/6207880e3934727c284b9e38c1725b2a362a9f05))
* **users:** delete statement PDF after retention commit ([#1210](https://github.com/TurtleOld/hasta-la-vista-money/issues/1210)) ([db8c881](https://github.com/TurtleOld/hasta-la-vista-money/commit/db8c88141850aeb3983863f647a39a732032ac35))
* **users:** fix post-retention statement lifecycle and audit scrubbing ([#1220](https://github.com/TurtleOld/hasta-la-vista-money/issues/1220)) ([1b03e15](https://github.com/TurtleOld/hasta-la-vista-money/commit/1b03e15a320deebc967050acb144fad84c284647))
* **users:** harden statement replay, lock ordering, and audit visibility ([#1225](https://github.com/TurtleOld/hasta-la-vista-money/issues/1225)) ([aae6311](https://github.com/TurtleOld/hasta-la-vista-money/commit/aae6311c34366cf8a37f883564affe0d1a6ca8cf))
* **users:** keep repeated unresolved statement observations ([#1205](https://github.com/TurtleOld/hasta-la-vista-money/issues/1205)) ([9230659](https://github.com/TurtleOld/hasta-la-vista-money/commit/9230659916c30c66a11e24cd11e7c180400e45b2))
* **users:** keep statement import duplicates and dates consistent ([#1218](https://github.com/TurtleOld/hasta-la-vista-money/issues/1218)) ([caaf230](https://github.com/TurtleOld/hasta-la-vista-money/commit/caaf230dd0cf51e8040e20023acc2d6bc1f51775))
* **users:** preserve bank statement rows and signed amounts ([#1217](https://github.com/TurtleOld/hasta-la-vista-money/issues/1217)) ([204d827](https://github.com/TurtleOld/hasta-la-vista-money/commit/204d82776aca41cc83412c55b40f1c3b849863b1))
* **users:** publish statement coverage on every successful parse ([#1195](https://github.com/TurtleOld/hasta-la-vista-money/issues/1195)) ([fbc24fd](https://github.com/TurtleOld/hasta-la-vista-money/commit/fbc24fd37d80d6a8f28228c5d4b79fd2d1c5af09))
* **users:** stop stale statement run after retention cleanup ([#1198](https://github.com/TurtleOld/hasta-la-vista-money/issues/1198)) ([d0b3a4e](https://github.com/TurtleOld/hasta-la-vista-money/commit/d0b3a4e7f0bff42b65d9fed5354d071ecdb47c90))


### ⚡ Производительность

* **users:** batch statement import work and remove dead services ([#1224](https://github.com/TurtleOld/hasta-la-vista-money/issues/1224)) ([22fcec5](https://github.com/TurtleOld/hasta-la-vista-money/commit/22fcec5ab49aa9f9152aa6efe6a822931e4b8eee))


### ♻️ Рефакторинг

* **users:** finalize markup bulk post once and remove dead code ([#1227](https://github.com/TurtleOld/hasta-la-vista-money/issues/1227)) ([9ef5da4](https://github.com/TurtleOld/hasta-la-vista-money/commit/9ef5da4aa63d8b4ebf58f44e8da6600f39e937a4))


### 📚 Документация

* **finance_account:** document accounting control domain decisions ([#1177](https://github.com/TurtleOld/hasta-la-vista-money/issues/1177)) ([abbbbbf](https://github.com/TurtleOld/hasta-la-vista-money/commit/abbbbbf7d3dbf766fb58db0a8b4915dcf9de8861))

## [2.25.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.24.0...v2.25.0) (2026-11-16)


### ✨ Новые возможности

* **finance_account:** separate balance trends by account type ([#1171](https://github.com/TurtleOld/hasta-la-vista-money/issues/1171)) ([0965a52](https://github.com/TurtleOld/hasta-la-vista-money/commit/0965a521a1d07b80ddee65ddd42edab3a04a77d5))
* **receipts:** prioritize camera in mobile scanner ([#1176](https://github.com/TurtleOld/hasta-la-vista-money/issues/1176)) ([587ad80](https://github.com/TurtleOld/hasta-la-vista-money/commit/587ad806fb9099d9f2da9e3b1eca71cc54079b57))


### 🐛 Исправления

* **finance_account:** clarify incoming statement income ([#1169](https://github.com/TurtleOld/hasta-la-vista-money/issues/1169)) ([1a0d34f](https://github.com/TurtleOld/hasta-la-vista-money/commit/1a0d34f5696bcfdcebc07269b77d042f63fb1e4a))
* **finance_account:** explain balance changes and account scope ([#1170](https://github.com/TurtleOld/hasta-la-vista-money/issues/1170)) ([8ebfc33](https://github.com/TurtleOld/hasta-la-vista-money/commit/8ebfc33706fc9c68028ff55167d85e5b8a94f5ef))
* **receipts:** scope scanner notifications to submitted receipts ([#1175](https://github.com/TurtleOld/hasta-la-vista-money/issues/1175)) ([55bd5b3](https://github.com/TurtleOld/hasta-la-vista-money/commit/55bd5b3fb4f800ea6ea8522ad3004dc6cf1d8a39))

## [2.24.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.23.0...v2.24.0) (2026-10-29)


### ✨ Новые возможности

* **finance_account:** open processed statements from upload history ([#1166](https://github.com/TurtleOld/hasta-la-vista-money/issues/1166)) ([4d2b77c](https://github.com/TurtleOld/hasta-la-vista-money/commit/4d2b77ce4fa357bfd9573b096a73da57a2d950f8))


### 🐛 Исправления

* **config:** enable debug toolbar only with DEBUG ([#1165](https://github.com/TurtleOld/hasta-la-vista-money/issues/1165)) ([8d1012a](https://github.com/TurtleOld/hasta-la-vista-money/commit/8d1012a9af4f07747d8a0f8bef3c004fa8122f63))
* **receipts:** support json_object-only and reasoning model providers ([#1164](https://github.com/TurtleOld/hasta-la-vista-money/issues/1164)) ([52dc3a5](https://github.com/TurtleOld/hasta-la-vista-money/commit/52dc3a56085c14a61b3922dd3b05b42ab85a874e))

## [2.23.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.22.3...v2.23.0) (2026-10-25)


### ✨ Новые возможности

* **receipts:** add scanner to mobile bottom nav and pwa shortcut ([#1155](https://github.com/TurtleOld/hasta-la-vista-money/issues/1155)) ([988f8ce](https://github.com/TurtleOld/hasta-la-vista-money/commit/988f8cef4445037eacbc51da2ab67f2d0ce69a68))
* **receipts:** keep qr scanner open between scans ([#1157](https://github.com/TurtleOld/hasta-la-vista-money/issues/1157)) ([7402020](https://github.com/TurtleOld/hasta-la-vista-money/commit/7402020e1dfb5cd3cdde69533c47a567581b23b0))
* **receipts:** open qr scanner directly with mode=scan ([#1154](https://github.com/TurtleOld/hasta-la-vista-money/issues/1154)) ([04b4455](https://github.com/TurtleOld/hasta-la-vista-money/commit/04b445502d354df30f48581c9613f52bc6484fd6))
* **receipts:** preselect account of last added receipt ([#1153](https://github.com/TurtleOld/hasta-la-vista-money/issues/1153)) ([71ec0e4](https://github.com/TurtleOld/hasta-la-vista-money/commit/71ec0e4c9ebc29f011804231717d5010b9382731))
* **receipts:** rework mobile receipt list actions ([#1158](https://github.com/TurtleOld/hasta-la-vista-money/issues/1158)) ([a53f1b8](https://github.com/TurtleOld/hasta-la-vista-money/commit/a53f1b86919b289ff8132632d0e021a359a1626e))


### 🐛 Исправления

* **finance_account:** restyle bank statement upload and move pages to finances ([#1149](https://github.com/TurtleOld/hasta-la-vista-money/issues/1149)) ([1cd43a3](https://github.com/TurtleOld/hasta-la-vista-money/commit/1cd43a331394c66e7c00911770b531d26b4a7bc2))
* **users:** parse new ozon statement format and explain parse errors ([#1147](https://github.com/TurtleOld/hasta-la-vista-money/issues/1147)) ([c02745b](https://github.com/TurtleOld/hasta-la-vista-money/commit/c02745b7c5402c163548ed37055cfd0fbaabcad1))
* **users:** remove bank statement upload link from profile ([#1151](https://github.com/TurtleOld/hasta-la-vista-money/issues/1151)) ([9414914](https://github.com/TurtleOld/hasta-la-vista-money/commit/941491499e042ed7f5d1870ea17ca9b942680af9))


### ♻️ Рефакторинг

* **core:** render js icons as inline svg ([#1152](https://github.com/TurtleOld/hasta-la-vista-money/issues/1152)) ([329f7b6](https://github.com/TurtleOld/hasta-la-vista-money/commit/329f7b6234adb46d7d1fde498a0059f82d9fc024))
* **core:** replace bootstrap icons with inline svg ([#1150](https://github.com/TurtleOld/hasta-la-vista-money/issues/1150)) ([8c9a8d0](https://github.com/TurtleOld/hasta-la-vista-money/commit/8c9a8d04c6256ee74208b086b2a8c55d64cd2c65))
* **receipts:** move scanned qr enqueue logic to processing service ([#1156](https://github.com/TurtleOld/hasta-la-vista-money/issues/1156)) ([1a6e848](https://github.com/TurtleOld/hasta-la-vista-money/commit/1a6e848c7f43e9bd26a8e814ffffc0a379978033))

## [2.22.3](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.22.2...v2.22.3) (2026-10-24)


### 🐛 Исправления

* **users:** stop statement markup from posting skipped and duplicate rows ([#1145](https://github.com/TurtleOld/hasta-la-vista-money/issues/1145)) ([79486a1](https://github.com/TurtleOld/hasta-la-vista-money/commit/79486a1d8358bdc46bb04680366241f0fe361a1b))

## [2.22.2](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.22.1...v2.22.2) (2026-10-23)


### 🐛 Исправления

* **core:** hash static file names so browsers fetch new assets ([#1143](https://github.com/TurtleOld/hasta-la-vista-money/issues/1143)) ([41aba2a](https://github.com/TurtleOld/hasta-la-vista-money/commit/41aba2a5e76a6706f7ff7b30e13f136e60ca0c03))
* **users:** flag probable duplicates and restyle statement markup ([#1141](https://github.com/TurtleOld/hasta-la-vista-money/issues/1141)) ([747c332](https://github.com/TurtleOld/hasta-la-vista-money/commit/747c3325028bd1b6a1b080516aacc2ea03f606ac))
* **users:** post all statement markup rows with one submit ([#1144](https://github.com/TurtleOld/hasta-la-vista-money/issues/1144)) ([df13ce4](https://github.com/TurtleOld/hasta-la-vista-money/commit/df13ce45fb5185f98666b8f973d8e72de17519e1))

## [2.22.1](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.22.0...v2.22.1) (2026-10-21)


### 🐛 Исправления

* **receipts:** make the qr scanner camera usable on phones ([#1139](https://github.com/TurtleOld/hasta-la-vista-money/issues/1139)) ([e7f03ca](https://github.com/TurtleOld/hasta-la-vista-money/commit/e7f03cacb91ae0d6cd5b747c4c3d53222b37cf4c))


### ♻️ Рефакторинг

* **ci:** run migrations in entrypoint, drop one-shot prod services ([#1138](https://github.com/TurtleOld/hasta-la-vista-money/issues/1138)) ([71a5f09](https://github.com/TurtleOld/hasta-la-vista-money/commit/71a5f09333c9426ddf176291726b87801737269c))

## [2.22.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.21.0...v2.22.0) (2026-10-18)


### Features

* **expense:** add protected balance adjustment system categories ([#1113](https://github.com/TurtleOld/hasta-la-vista-money/issues/1113)) ([fdfb1e9](https://github.com/TurtleOld/hasta-la-vista-money/commit/fdfb1e958ab1250919794e367d5ad9e50f60f33b))
* **finance_account:** add balance adjustment operation ([#1114](https://github.com/TurtleOld/hasta-la-vista-money/issues/1114)) ([236f09b](https://github.com/TurtleOld/hasta-la-vista-money/commit/236f09b80e139fb89f2fb595cb937342da227ae8))
* **finance_account:** add optional unique account number ([#1126](https://github.com/TurtleOld/hasta-la-vista-money/issues/1126)) ([779d711](https://github.com/TurtleOld/hasta-la-vista-money/commit/779d7114a7c5d540dad00cc983efe0179ff7ef09))
* **finance_account:** archive regular accounts and delete only without movements ([#1116](https://github.com/TurtleOld/hasta-la-vista-money/issues/1116)) ([77b360d](https://github.com/TurtleOld/hasta-la-vista-money/commit/77b360df2d8a2ab6bd60c227113e15e2548963e3))
* **finance_account:** close repayments by user decision and show analytics in one currency ([#1121](https://github.com/TurtleOld/hasta-la-vista-money/issues/1121)) ([d22dfd8](https://github.com/TurtleOld/hasta-la-vista-money/commit/d22dfd856f519b8e1fe72a33447835775695c997))
* **loan:** delete loan payment and guard loan deletion ([#1118](https://github.com/TurtleOld/hasta-la-vista-money/issues/1118)) ([496a3d7](https://github.com/TurtleOld/hasta-la-vista-money/commit/496a3d7054c349830932dc6372cf361b2b1651ef))
* **loan:** post loan payment as a financial movement ([#1117](https://github.com/TurtleOld/hasta-la-vista-money/issues/1117)) ([39749be](https://github.com/TurtleOld/hasta-la-vista-money/commit/39749be3d6157d85edabefdb93ea693aebe66675))
* **receipts:** add take photo fallback to the qr scanner ([#1107](https://github.com/TurtleOld/hasta-la-vista-money/issues/1107)) ([ac100c6](https://github.com/TurtleOld/hasta-la-vista-money/commit/ac100c6c25a3dfd2d2ac3b052acec3099e8bf7c3))
* **receipts:** auto-zoom qr scanner instead of manual slider ([#1083](https://github.com/TurtleOld/hasta-la-vista-money/issues/1083)) ([f74cfa7](https://github.com/TurtleOld/hasta-la-vista-money/commit/f74cfa7fddc032699e6c95f3afd47c1e03e3594f))
* **receipts:** pick main camera and magnify unread qr codes ([#1082](https://github.com/TurtleOld/hasta-la-vista-money/issues/1082)) ([0555d76](https://github.com/TurtleOld/hasta-la-vista-money/commit/0555d769c0152eddd41a47c5fbe36d442d6577c8))
* **receipts:** show live scan hints above the qr frame ([#1084](https://github.com/TurtleOld/hasta-la-vista-money/issues/1084)) ([6353087](https://github.com/TurtleOld/hasta-la-vista-money/commit/63530874dd35fbe4af70711472b598f332478d00))
* **users:** add markup screen for rosdorbank statement rows ([#1130](https://github.com/TurtleOld/hasta-la-vista-money/issues/1130)) ([aa7599c](https://github.com/TurtleOld/hasta-la-vista-money/commit/aa7599c7968aa830299ca4e8326be8af8cb19b2a))
* **users:** bulk markup of statement rows ([#1134](https://github.com/TurtleOld/hasta-la-vista-money/issues/1134)) ([7d4d9e3](https://github.com/TurtleOld/hasta-la-vista-money/commit/7d4d9e390f4f1957c687ef5562527561306b30de))
* **users:** create category from statement markup screen ([#1131](https://github.com/TurtleOld/hasta-la-vista-money/issues/1131)) ([cc73799](https://github.com/TurtleOld/hasta-la-vista-money/commit/cc7379974a04377dea0a28013a084963f27af1d1))
* **users:** keep rosdorbank statement rows awaiting markup ([#1128](https://github.com/TurtleOld/hasta-la-vista-money/issues/1128)) ([5d4f515](https://github.com/TurtleOld/hasta-la-vista-money/commit/5d4f515d506e3e6cdf499bf9c47df6b4d7715ff0))
* **users:** mark statement rows as own account transfers ([#1132](https://github.com/TurtleOld/hasta-la-vista-money/issues/1132)) ([d78b3dc](https://github.com/TurtleOld/hasta-la-vista-money/commit/d78b3dcc0210f0dd1f25d2a5436b7cc764eca796))
* **users:** parse rosdorbank account statements ([#1127](https://github.com/TurtleOld/hasta-la-vista-money/issues/1127)) ([ceea2b9](https://github.com/TurtleOld/hasta-la-vista-money/commit/ceea2b9a82f58eab5ce88036b61d60ed1fb271f9))
* **users:** remember merchant category for statement rows ([#1133](https://github.com/TurtleOld/hasta-la-vista-money/issues/1133)) ([c7274e1](https://github.com/TurtleOld/hasta-la-vista-money/commit/c7274e1f87319c489fc9f8d1d7ec89b6b0aeaf4e))
* **users:** show balance discrepancy after markup and remind about pending rows ([#1135](https://github.com/TurtleOld/hasta-la-vista-money/issues/1135)) ([18d62f7](https://github.com/TurtleOld/hasta-la-vista-money/commit/18d62f711cd92da43bd6460a926503ff19c5c5f9))


### Bug Fixes

* **api:** block balance writes via account API and deposit receipts ([#1080](https://github.com/TurtleOld/hasta-la-vista-money/issues/1080)) ([4293a42](https://github.com/TurtleOld/hasta-la-vista-money/commit/4293a42561b43baf2623ac2536ecf12efaca4842))
* **api:** harden minor security gaps and remove dead code ([#1103](https://github.com/TurtleOld/hasta-la-vista-money/issues/1103)) ([97f61a5](https://github.com/TurtleOld/hasta-la-vista-money/commit/97f61a55eee4e249a1f2ac143d9c2dd16ec9aabe))
* **auth:** enforce csrf for cookie-based jwt authentication ([#1087](https://github.com/TurtleOld/hasta-la-vista-money/issues/1087)) ([0dac392](https://github.com/TurtleOld/hasta-la-vista-money/commit/0dac392de3adb2ede9a1ce8c75d8959cd4e0500b))
* **auth:** prevent open redirect after login ([#1077](https://github.com/TurtleOld/hasta-la-vista-money/issues/1077)) ([fd11689](https://github.com/TurtleOld/hasta-la-vista-money/commit/fd116891468247d5383f64a237c89cb7c656c3a9))
* **auth:** revoke refresh tokens on logout and password change ([#1097](https://github.com/TurtleOld/hasta-la-vista-money/issues/1097)) ([b21e85b](https://github.com/TurtleOld/hasta-la-vista-money/commit/b21e85b585ffdefa7a808b2749f8673308866926))
* **auth:** use proxy-aware client ip for throttling ([#1096](https://github.com/TurtleOld/hasta-la-vista-money/issues/1096)) ([cecffe4](https://github.com/TurtleOld/hasta-la-vista-money/commit/cecffe47dbe81883e74f06ff7f7ba55e4ef41094))
* **ci:** stop publishing db, redis and app ports in prod compose ([#1091](https://github.com/TurtleOld/hasta-la-vista-money/issues/1091)) ([a41c622](https://github.com/TurtleOld/hasta-la-vista-money/commit/a41c622c14f7520c8c110f0f1eb2fbf52d954520))
* **config:** route app logs through structlog ([#1095](https://github.com/TurtleOld/hasta-la-vista-money/issues/1095)) ([eb799cc](https://github.com/TurtleOld/hasta-la-vista-money/commit/eb799ccc125dc041eaac39daebbf3f66944fc334))
* **deposits:** stop double-counting deposit events in balance history ([#1094](https://github.com/TurtleOld/hasta-la-vista-money/issues/1094)) ([de8c5d6](https://github.com/TurtleOld/hasta-la-vista-money/commit/de8c5d61172951e80dd1e7e691a4adc119047ab2))
* **finance_account:** count cash withdrawals as debt outside grace period ([#1104](https://github.com/TurtleOld/hasta-la-vista-money/issues/1104)) ([855ef23](https://github.com/TurtleOld/hasta-la-vista-money/commit/855ef2397d82dd143e729a44602a4b2b97973ef4))
* **finance_account:** defer copied transactions until save ([#1089](https://github.com/TurtleOld/hasta-la-vista-money/issues/1089)) ([fc9acfb](https://github.com/TurtleOld/hasta-la-vista-money/commit/fc9acfbf0fdb227fedc31fa0a08729d2531dd44a))
* **finance_account:** keep balance and lock currency when editing an account ([#1112](https://github.com/TurtleOld/hasta-la-vista-money/issues/1112)) ([6407148](https://github.com/TurtleOld/hasta-la-vista-money/commit/64071480ae875c56a88206d6abe0e5e72782ad23))
* **finance_account:** make money fields read-only in admin ([#1120](https://github.com/TurtleOld/hasta-la-vista-money/issues/1120)) ([eb62e2a](https://github.com/TurtleOld/hasta-la-vista-money/commit/eb62e2ac40081accafb91fcf1aa52e1aa7758975))
* **finance_account:** reject cross-currency transfers and deposit deletions ([#1079](https://github.com/TurtleOld/hasta-la-vista-money/issues/1079)) ([33e1829](https://github.com/TurtleOld/hasta-la-vista-money/commit/33e1829292d3c5c799d4368a518ca255bbd00cd4))
* **finance_account:** restore finance date picker interaction and styling ([#1088](https://github.com/TurtleOld/hasta-la-vista-money/issues/1088)) ([6c47ee4](https://github.com/TurtleOld/hasta-la-vista-money/commit/6c47ee430450043a6f6774cc29a9f7a61162215b))
* **loan:** restrict loan deletion to the owner and delete atomically ([#1074](https://github.com/TurtleOld/hasta-la-vista-money/issues/1074)) ([11a78a6](https://github.com/TurtleOld/hasta-la-vista-money/commit/11a78a632d471591b3903e42400654a8b6bc20cd))
* **loan:** use ISO default currency for loan accounts ([#1102](https://github.com/TurtleOld/hasta-la-vista-money/issues/1102)) ([2aaa968](https://github.com/TurtleOld/hasta-la-vista-money/commit/2aaa968dde0d8ef49faeb3bce20039d0e3289797))
* **receipts:** align receipt card actions and replace dead icons ([#1129](https://github.com/TurtleOld/hasta-la-vista-money/issues/1129)) ([6351c68](https://github.com/TurtleOld/hasta-la-vista-money/commit/6351c68960032501a925762c7cb8ca3ee271efb3))
* **transactions:** exclude balance adjustments from analytics ([#1115](https://github.com/TurtleOld/hasta-la-vista-money/issues/1115)) ([9c4a4c3](https://github.com/TurtleOld/hasta-la-vista-money/commit/9c4a4c3cdfd44c97d187d85feb3982d58d0692d9))
* **users:** apply readable users to receipt, deposit and transaction detail ([#1109](https://github.com/TurtleOld/hasta-la-vista-money/issues/1109)) ([7306c91](https://github.com/TurtleOld/hasta-la-vista-money/commit/7306c9134336b9e8fb39083bb3f2620c66098e15))
* **users:** close public media access and randomize upload names ([#1090](https://github.com/TurtleOld/hasta-la-vista-money/issues/1090)) ([6657e1f](https://github.com/TurtleOld/hasta-la-vista-money/commit/6657e1f20c730be0830442b7815c2bb55a40b2ac))
* **users:** create a personal default family group per user ([#1076](https://github.com/TurtleOld/hasta-la-vista-money/issues/1076)) ([401e7fc](https://github.com/TurtleOld/hasta-la-vista-money/commit/401e7fc884d57c189a4834a6b024f7f24331e593))
* **users:** create family groups only explicitly ([#1105](https://github.com/TurtleOld/hasta-la-vista-money/issues/1105)) ([51c9930](https://github.com/TurtleOld/hasta-la-vista-money/commit/51c9930a1a5dbb2e0e7f0266dd36a2fdc717facc))
* **users:** guard movements linked to statement rows ([#1119](https://github.com/TurtleOld/hasta-la-vista-money/issues/1119)) ([1e2225f](https://github.com/TurtleOld/hasta-la-vista-money/commit/1e2225fce8cc265d7a43079106bb2044fee46469))
* **users:** invalidate statistics cache for group members, budgets and plans ([#1110](https://github.com/TurtleOld/hasta-la-vista-money/issues/1110)) ([6b9ea36](https://github.com/TurtleOld/hasta-la-vista-money/commit/6b9ea36e3d867c3db2d884e81b16fa7db22bfe9f))
* **users:** keep statistics cache version from resetting to stale keys ([#1123](https://github.com/TurtleOld/hasta-la-vista-money/issues/1123)) ([ff80e94](https://github.com/TurtleOld/hasta-la-vista-money/commit/ff80e94dff25f6cb34a864c69c9cc418f7deb8a8))
* **users:** make bank statement import resumable ([#1093](https://github.com/TurtleOld/hasta-la-vista-money/issues/1093)) ([ba6ea3c](https://github.com/TurtleOld/hasta-la-vista-money/commit/ba6ea3c8351ad80945433c02c514595d1d338b60))
* **users:** remove direct group member add ([#1106](https://github.com/TurtleOld/hasta-la-vista-money/issues/1106)) ([d432688](https://github.com/TurtleOld/hasta-la-vista-money/commit/d432688c85f735f639cdebe9ae61eb1dfe0b7372))
* **users:** require POST and expire family group invites ([#1081](https://github.com/TurtleOld/hasta-la-vista-money/issues/1081)) ([51eeff9](https://github.com/TurtleOld/hasta-la-vista-money/commit/51eeff9ea0349dada1348f647090400b0cf51ee7))
* **users:** scope audit and export to explicit group and hide viewer write buttons ([#1111](https://github.com/TurtleOld/hasta-la-vista-money/issues/1111)) ([3e3c837](https://github.com/TurtleOld/hasta-la-vista-money/commit/3e3c837639cca16723c708063af0cd6dfff8ddf0))
* **users:** scope profile and groups api to the current user ([#1078](https://github.com/TurtleOld/hasta-la-vista-money/issues/1078)) ([0c02ce4](https://github.com/TurtleOld/hasta-la-vista-money/commit/0c02ce46039a9b27c1a44c53d0d8e67aad76309a))


### Performance Improvements

* **finance_account:** paginate finances page in the database ([#1099](https://github.com/TurtleOld/hasta-la-vista-money/issues/1099)) ([99af604](https://github.com/TurtleOld/hasta-la-vista-money/commit/99af6049f2501fb5e2ad79b49d27f4bbe7cd5169))
* **receipts:** bulk-delete receipt products and classify statement rows outside transactions ([#1125](https://github.com/TurtleOld/hasta-la-vista-money/issues/1125)) ([5edf8a4](https://github.com/TurtleOld/hasta-la-vista-money/commit/5edf8a4932b26ec173da863e997145021d61e95b))
* **system:** share one read context across audit feed page ([#1100](https://github.com/TurtleOld/hasta-la-vista-money/issues/1100)) ([6d89f35](https://github.com/TurtleOld/hasta-la-vista-money/commit/6d89f3576531734e94e8052838d2b8361fc4518b))
* **users:** cache statistics aggregates without table state ([#1098](https://github.com/TurtleOld/hasta-la-vista-money/issues/1098)) ([29d4202](https://github.com/TurtleOld/hasta-la-vista-money/commit/29d42029333e5e9603abe68d8d887cf0106856ba))
* **users:** remove n+1 queries on detailed statistics page ([#1101](https://github.com/TurtleOld/hasta-la-vista-money/issues/1101)) ([2887233](https://github.com/TurtleOld/hasta-la-vista-money/commit/2887233574436ca1343d6faf8b1325915d720005))


### Documentation

* **budget:** allow family members to plan and edit the shared budget ([#1122](https://github.com/TurtleOld/hasta-la-vista-money/issues/1122)) ([3275080](https://github.com/TurtleOld/hasta-la-vista-money/commit/3275080ecb3248c6fbba29a8f0d955fc823a1b43))

## [2.21.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.20.0...v2.21.0) (2026-10-13)


### Features

* **receipts:** record processing error code and stage with automatic retries ([#1069](https://github.com/TurtleOld/hasta-la-vista-money/issues/1069)) ([cebf3f3](https://github.com/TurtleOld/hasta-la-vista-money/commit/cebf3f3be22f14095f13e63a43d920591f09664c))


### Bug Fixes

* **receipts:** accept free product lines and share line rule with edit form ([#1067](https://github.com/TurtleOld/hasta-la-vista-money/issues/1067)) ([ca20f8f](https://github.com/TurtleOld/hasta-la-vista-money/commit/ca20f8fc8e8e177c4dd29b4cec781c23013a8064))
* **users:** match statement rows against recorded transfers ([#1068](https://github.com/TurtleOld/hasta-la-vista-money/issues/1068)) ([698d3d2](https://github.com/TurtleOld/hasta-la-vista-money/commit/698d3d2b41d8bc195dde386faf5dd6223530049e))
* **users:** subtract repayments after statement from mandatory payment ([#1063](https://github.com/TurtleOld/hasta-la-vista-money/issues/1063)) ([73408bf](https://github.com/TurtleOld/hasta-la-vista-money/commit/73408bf4ae89b6fd323578b619730857ddf45ca5))

## [2.20.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.19.1...v2.20.0) (2026-09-27)


### Features

* **finance_account:** forbid income on credit cards and track pending repayments ([#1061](https://github.com/TurtleOld/hasta-la-vista-money/issues/1061)) ([753384e](https://github.com/TurtleOld/hasta-la-vista-money/commit/753384e3160be00e091f745d57023d9d02f37e15))


### Bug Fixes

* **finance_account:** align credit card debt and grace block with the bank ([#1060](https://github.com/TurtleOld/hasta-la-vista-money/issues/1060)) ([72099bd](https://github.com/TurtleOld/hasta-la-vista-money/commit/72099bdc504ff105a765b0660a477e437f991c51))
* **finance_account:** derive credit card debt from account balance in statistics ([#1058](https://github.com/TurtleOld/hasta-la-vista-money/issues/1058)) ([95518e1](https://github.com/TurtleOld/hasta-la-vista-money/commit/95518e106ca785513738aa04bd8359aa9894c260))
* **users:** use local date for dashboard period boundaries ([#1062](https://github.com/TurtleOld/hasta-la-vista-money/issues/1062)) ([9782134](https://github.com/TurtleOld/hasta-la-vista-money/commit/9782134481ba787d14577503c49a80c18fdbbb44))

## [2.19.1](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.19.0...v2.19.1) (2026-09-23)


### Documentation

* add agent skills docs and receipt QR decoder ADR ([#1055](https://github.com/TurtleOld/hasta-la-vista-money/issues/1055)) ([179befd](https://github.com/TurtleOld/hasta-la-vista-money/commit/179befd2bee8a76c34630362debe32b1816f99b9))

## [2.19.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.18.1...v2.19.0) (2026-09-21)


### Features

* **deposits:** publish deposit balance movements via a protocol ([#1047](https://github.com/TurtleOld/hasta-la-vista-money/issues/1047)) ([5ffaf9c](https://github.com/TurtleOld/hasta-la-vista-money/commit/5ffaf9c5f4dcb2c24806294e47b9b80a3a8b7e51))
* **finance_account:** add BalanceHistoryService to reconstruct past balances ([#1048](https://github.com/TurtleOld/hasta-la-vista-money/issues/1048)) ([d57e946](https://github.com/TurtleOld/hasta-la-vista-money/commit/d57e9462ec4ffa2c143096e3fd226e379158aa85))


### Bug Fixes

* **receipts:** use BalanceHistoryService for insufficient-funds check ([#1050](https://github.com/TurtleOld/hasta-la-vista-money/issues/1050)) ([3e90523](https://github.com/TurtleOld/hasta-la-vista-money/commit/3e90523076aa3dbe1e4efd6981a017c324c1cf14))


### Documentation

* extend financial movement term and record balance facade ADR ([#1045](https://github.com/TurtleOld/hasta-la-vista-money/issues/1045)) ([a2c3b19](https://github.com/TurtleOld/hasta-la-vista-money/commit/a2c3b192e5b2a466cc3fa93d782fe6a768db73d3))

## [2.18.1](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.18.0...v2.18.1) (2026-09-15)


### Bug Fixes

* **finance_account:** fix mobile usability across accounts, receipts and finances ([#1043](https://github.com/TurtleOld/hasta-la-vista-money/issues/1043)) ([eca3eb3](https://github.com/TurtleOld/hasta-la-vista-money/commit/eca3eb3a1f9448abec463c3da549c20b3b592f2c))

## [2.18.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.17.0...v2.18.0) (2026-09-13)


### Features

* **deposits:** improve interest payout visibility and confirmation UX ([#1021](https://github.com/TurtleOld/hasta-la-vista-money/issues/1021)) ([b865974](https://github.com/TurtleOld/hasta-la-vista-money/commit/b8659742207239f071e14b7736c64b27482c3435))
* **system:** add caption phrase and field-derived account titles ([#1033](https://github.com/TurtleOld/hasta-la-vista-money/issues/1033)) ([4cf21e0](https://github.com/TurtleOld/hasta-la-vista-money/commit/4cf21e0d25938f5b9581079c06e0e37081d00278))
* **system:** add kind, account and period filters to audit feed ([#1037](https://github.com/TurtleOld/hasta-la-vista-money/issues/1037)) ([5bcb3f8](https://github.com/TurtleOld/hasta-la-vista-money/commit/5bcb3f87c4844abbb3728f2c0775f786a0c96167))
* **system:** assign audit operation kinds across services ([#1027](https://github.com/TurtleOld/hasta-la-vista-money/issues/1027)) ([8293df7](https://github.com/TurtleOld/hasta-la-vista-money/commit/8293df735bdde45fe47a553fbc846699ea34878c))
* **system:** assign audit operation kinds across services ([#1028](https://github.com/TurtleOld/hasta-la-vista-money/issues/1028)) ([d1580ac](https://github.com/TurtleOld/hasta-la-vista-money/commit/d1580ace6aacbffddee09ab9fc7e269216d97b02))
* **system:** collapse a statement import run into one audit operation ([#1039](https://github.com/TurtleOld/hasta-la-vista-money/issues/1039)) ([307fbf7](https://github.com/TurtleOld/hasta-la-vista-money/commit/307fbf72de090de66ece4e60477361bdbddbbed6))
* **system:** give every audit operation its own screen at the 768 px boundary ([#1035](https://github.com/TurtleOld/hasta-la-vista-money/issues/1035)) ([02a536b](https://github.com/TurtleOld/hasta-la-vista-money/commit/02a536b37f21eadab7878208001cec0f627fa11d))
* **system:** group audit history into operations in the feed ([#1029](https://github.com/TurtleOld/hasta-la-vista-money/issues/1029)) ([a3d466f](https://github.com/TurtleOld/hasta-la-vista-money/commit/a3d466fc59b6f00e0651237d36991ba0962cd9f3))
* **system:** make audit history readable through a field registry ([#1025](https://github.com/TurtleOld/hasta-la-vista-money/issues/1025)) ([5ac632a](https://github.com/TurtleOld/hasta-la-vista-money/commit/5ac632ac1f8d7a36c72d30f273c203dad119d9e7))
* **system:** name model and object in field-disclosure headers ([#1034](https://github.com/TurtleOld/hasta-la-vista-money/issues/1034)) ([867e129](https://github.com/TurtleOld/hasta-la-vista-money/commit/867e1297c3db02753774df1384e0ef40e189dfe6))
* **system:** render feed rows as readable consequence lines below 768 px ([#1036](https://github.com/TurtleOld/hasta-la-vista-money/issues/1036)) ([d7da1b0](https://github.com/TurtleOld/hasta-la-vista-money/commit/d7da1b0987603fc0bb2ae0ce439238dd93a39bd1))
* **system:** show balance chips and a signed total on the audit feed ([#1032](https://github.com/TurtleOld/hasta-la-vista-money/issues/1032)) ([1dab982](https://github.com/TurtleOld/hasta-la-vista-money/commit/1dab982f21a091d08d1f7e80c0112161dac20e3c))
* **system:** tag audit log entries with operation id and kind ([#1026](https://github.com/TurtleOld/hasta-la-vista-money/issues/1026)) ([56e26ca](https://github.com/TurtleOld/hasta-la-vista-money/commit/56e26caa85831b5d8cdf3ba3725fe72cbbd2efb8))
* **system:** turn the audit feed's filter panel into a chip row on narrow screens ([#1038](https://github.com/TurtleOld/hasta-la-vista-money/issues/1038)) ([38e58ba](https://github.com/TurtleOld/hasta-la-vista-money/commit/38e58baaf29bf8ad1296b92ada8357697c2caff9))


### Bug Fixes

* **system:** close the account balance audit chain ([#1031](https://github.com/TurtleOld/hasta-la-vista-money/issues/1031)) ([bcdf999](https://github.com/TurtleOld/hasta-la-vista-money/commit/bcdf999ab0c01b0dd74ebf769c833e7465397d6e))
* **system:** stop the audit feed's inline disclosure from repeating the row ([#1040](https://github.com/TurtleOld/hasta-la-vista-money/issues/1040)) ([5398f24](https://github.com/TurtleOld/hasta-la-vista-money/commit/5398f24c02e2f63d79fd1d86d00ecb088eede2e0))

## [2.17.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.16.1...v2.17.0) (2026-09-04)


### Features

* **deposits:** clarify interest confirmation and add payout schedule correction ([#1020](https://github.com/TurtleOld/hasta-la-vista-money/issues/1020)) ([222dd3f](https://github.com/TurtleOld/hasta-la-vista-money/commit/222dd3f8ef2caf1ce4f8c480978e2b99a1e6e427))


### Bug Fixes

* **deposits:** explain and collapse the event reversal form ([#1018](https://github.com/TurtleOld/hasta-la-vista-money/issues/1018)) ([665938c](https://github.com/TurtleOld/hasta-la-vista-money/commit/665938cd343ccd7d28186d9c50fc34e43393cbf3))
* **deposits:** surface field-level errors when capitalizing interest ([#1017](https://github.com/TurtleOld/hasta-la-vista-money/issues/1017)) ([cc2ff2b](https://github.com/TurtleOld/hasta-la-vista-money/commit/cc2ff2b2b747d0141d419c9fcb4099e2a836a1ea))

## [2.16.1](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.16.0...v2.16.1) (2026-09-02)


### Bug Fixes

* **receipts:** skip amount cross-check for weighed goods with fractional quantity ([#1015](https://github.com/TurtleOld/hasta-la-vista-money/issues/1015)) ([af399ef](https://github.com/TurtleOld/hasta-la-vista-money/commit/af399ef6839070ef6a0b1954d0e8d2c2abcf8791))

## [2.16.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.15.0...v2.16.0) (2026-09-02)


### Features

* **pwa:** replace app icon set with new dibbed.dev icon pack ([#1008](https://github.com/TurtleOld/hasta-la-vista-money/issues/1008)) ([4ab3353](https://github.com/TurtleOld/hasta-la-vista-money/commit/4ab3353bc111f5fa62902d7036fa54c18fe7d4cd))
* **statistics:** add dynamics summary cards and expense moving average ([#1010](https://github.com/TurtleOld/hasta-la-vista-money/issues/1010)) ([f0168f1](https://github.com/TurtleOld/hasta-la-vista-money/commit/f0168f10508d7b88c73afbcf5a6ca6d10eaed34d))
* **statistics:** add frequently-purchased products block with drill-down ([#1014](https://github.com/TurtleOld/hasta-la-vista-money/issues/1014)) ([bea09f6](https://github.com/TurtleOld/hasta-la-vista-money/commit/bea09f63565869845c8948984db7b967269d0d5c))
* **statistics:** add Plan/Fact engagement feedback and suggested plan ([#1012](https://github.com/TurtleOld/hasta-la-vista-money/issues/1012)) ([bf7f4fe](https://github.com/TurtleOld/hasta-la-vista-money/commit/bf7f4feee5cc32c9e35eed8b24a4eebaf73789e1))
* **statistics:** add receipts category-share donut chart with drill-down ([#1013](https://github.com/TurtleOld/hasta-la-vista-money/issues/1013)) ([91c2e47](https://github.com/TurtleOld/hasta-la-vista-money/commit/91c2e4793881db5c04097875fbbe4de10ef3a15e))
* **statistics:** consolidating the "Budgets" tab into the "Plan/Fact" ([#1011](https://github.com/TurtleOld/hasta-la-vista-money/issues/1011)) ([c0b8cee](https://github.com/TurtleOld/hasta-la-vista-money/commit/c0b8ceea23036ddc3f9e6517ee14415ec945a6bb))
* **statistics:** split dynamics chart into flow and balance ([#1007](https://github.com/TurtleOld/hasta-la-vista-money/issues/1007)) ([8a8b3e2](https://github.com/TurtleOld/hasta-la-vista-money/commit/8a8b3e2a4950ad68d84228426734eef1c03ff558))


### Bug Fixes

* **receipts:** improve actions and FNS processing ([#995](https://github.com/TurtleOld/hasta-la-vista-money/issues/995)) ([f6da7ab](https://github.com/TurtleOld/hasta-la-vista-money/commit/f6da7ab4cc21aac372b8a7be7a21a2671dbe396c))
* **receipts:** tolerate 1-kopeck rounding in receipt amount validation ([#1009](https://github.com/TurtleOld/hasta-la-vista-money/issues/1009)) ([2df0dd3](https://github.com/TurtleOld/hasta-la-vista-money/commit/2df0dd3edfd161ed2e1f0b43ef56110cd3c3aa9e))


### Documentation

* **context:** add statistics budget and product-category glossary terms ([#1004](https://github.com/TurtleOld/hasta-la-vista-money/issues/1004)) ([d02952a](https://github.com/TurtleOld/hasta-la-vista-money/commit/d02952ac4ec18c24052b4652257e6b5e61f2ead0))

## [2.15.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.14.0...v2.15.0) (2026-08-30)


### Features

* **receipts:** show product categories in receipt details ([#992](https://github.com/TurtleOld/hasta-la-vista-money/issues/992)) ([ad00526](https://github.com/TurtleOld/hasta-la-vista-money/commit/ad005264c76923eb90e2f1761166ad5edb7f74ef))

## [2.14.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.13.0...v2.14.0) (2026-08-30)


### Features

* **receipts:** add external category fallback ([#988](https://github.com/TurtleOld/hasta-la-vista-money/issues/988)) ([65235cd](https://github.com/TurtleOld/hasta-la-vista-money/commit/65235cd6453724f7a48562e765637a2c3d8307d9))
* **receipts:** add product category directory ([#985](https://github.com/TurtleOld/hasta-la-vista-money/issues/985)) ([26db95d](https://github.com/TurtleOld/hasta-la-vista-money/commit/26db95d4bc8e226b4c4db6211b6bc3848f27177e))
* **receipts:** add semantic product category matching ([#987](https://github.com/TurtleOld/hasta-la-vista-money/issues/987)) ([d3ee44a](https://github.com/TurtleOld/hasta-la-vista-money/commit/d3ee44a4035031a73ee5b31d78c7293fb8f8dc9c))
* **receipts:** conduct scanned receipts automatically ([#983](https://github.com/TurtleOld/hasta-la-vista-money/issues/983)) ([f0145dc](https://github.com/TurtleOld/hasta-la-vista-money/commit/f0145dce0ca32f18314624056d51ed08d3a98959))
* **receipts:** pin name matches and add writing-match categorization ([#986](https://github.com/TurtleOld/hasta-la-vista-money/issues/986)) ([ffaccd9](https://github.com/TurtleOld/hasta-la-vista-money/commit/ffaccd9cc18efe52d67ee8ae4019fd9fa0de9ff7))
* **receipts:** propose and merge twin product categories ([#990](https://github.com/TurtleOld/hasta-la-vista-money/issues/990)) ([99d0ee0](https://github.com/TurtleOld/hasta-la-vista-money/commit/99d0ee0370703cbaeac0d145a6966e71212726e9))
* **receipts:** remember human category corrections ([#989](https://github.com/TurtleOld/hasta-la-vista-money/issues/989)) ([edfd8b2](https://github.com/TurtleOld/hasta-la-vista-money/commit/edfd8b22dfc0a4965eeee3a466a6542c4904f40a))


### Bug Fixes

* **config:** run tests on postgres ([#980](https://github.com/TurtleOld/hasta-la-vista-money/issues/980)) ([b2d91a2](https://github.com/TurtleOld/hasta-la-vista-money/commit/b2d91a257cb16ad5fe1d96a4e610faca4bb18598))
* **users:** preserve legacy category model settings ([#982](https://github.com/TurtleOld/hasta-la-vista-money/issues/982)) ([c6dd577](https://github.com/TurtleOld/hasta-la-vista-money/commit/c6dd577cc5715edfd093ddf04cdca2973964cff2))

## [2.13.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.12.2...v2.13.0) (2026-08-23)


### Features

* **finance:** add daily date filter and per-user timezone ([#976](https://github.com/TurtleOld/hasta-la-vista-money/issues/976)) ([31d7d1b](https://github.com/TurtleOld/hasta-la-vista-money/commit/31d7d1bb11a2d91dbbab1969280817e5703e7841))

## [2.12.2](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.12.1...v2.12.2) (2026-08-21)


### Bug Fixes

* **finance_account:** separate family balance by account type ([#974](https://github.com/TurtleOld/hasta-la-vista-money/issues/974)) ([c511f4b](https://github.com/TurtleOld/hasta-la-vista-money/commit/c511f4b78af8110a343dbcf8b1a2d9f7130cc595))

## [2.12.1](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.12.0...v2.12.1) (2026-08-08)


### Bug Fixes

* **users:** compare bank by code instead of Bank instance in payment schedule ([#968](https://github.com/TurtleOld/hasta-la-vista-money/issues/968)) ([21f329d](https://github.com/TurtleOld/hasta-la-vista-money/commit/21f329df550e7036d3d5cb51de5210c00de5abda))

## [2.12.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.11.0...v2.12.0) (2026-08-07)


### Features

* **deposits:** add interest accrual start date, flexible rounding, and rate period overlap protection ([#966](https://github.com/TurtleOld/hasta-la-vista-money/issues/966)) ([e0cf1b8](https://github.com/TurtleOld/hasta-la-vista-money/commit/e0cf1b8fd30c95434a4a3e64c5c54730425d285f))
* **deposits:** add liquid principal withdrawals ([#944](https://github.com/TurtleOld/hasta-la-vista-money/issues/944)) ([c9a67bb](https://github.com/TurtleOld/hasta-la-vista-money/commit/c9a67bbccd3d84e1900779f47c86af30cb0b27a6))
* **deposits:** add reconciliation, external idempotency, and audit trail ([#957](https://github.com/TurtleOld/hasta-la-vista-money/issues/957)) ([700f490](https://github.com/TurtleOld/hasta-la-vista-money/commit/700f490b280aa250a32696b1f9e42d8bb1f8a99d))
* **deposits:** calculate expected interest payments ([#943](https://github.com/TurtleOld/hasta-la-vista-money/issues/943)) ([5521f1e](https://github.com/TurtleOld/hasta-la-vista-money/commit/5521f1ec9dc8f9cf15a63a91ebdc3751e964c45b))
* **deposits:** support floating rate for deposits ([#941](https://github.com/TurtleOld/hasta-la-vista-money/issues/941)) ([d24778f](https://github.com/TurtleOld/hasta-la-vista-money/commit/d24778f54dbd3af70dad0a4f9ec83d7cd53e7193))
* **deposits:** support term deposit top-ups ([#945](https://github.com/TurtleOld/hasta-la-vista-money/issues/945)) ([9f0f496](https://github.com/TurtleOld/hasta-la-vista-money/commit/9f0f496d803f323cf328176184d842fad1ad4261))
* **finance_account:** add basic term deposits ([#938](https://github.com/TurtleOld/hasta-la-vista-money/issues/938)) ([b190946](https://github.com/TurtleOld/hasta-la-vista-money/commit/b19094688b0d26643811a83dc78412a268f33f31))
* **finance_account:** capitalize actual interest payments ([#946](https://github.com/TurtleOld/hasta-la-vista-money/issues/946)) ([cd39f3a](https://github.com/TurtleOld/hasta-la-vista-money/commit/cd39f3a2f5e98eb9e96396695b3ba52a1e8824b3))
* **finance_account:** close deposits at planned maturity ([#953](https://github.com/TurtleOld/hasta-la-vista-money/issues/953)) ([baa4deb](https://github.com/TurtleOld/hasta-la-vista-money/commit/baa4debcf365ac4260aa8348fa1e626e81f6425e))
* **finance_account:** complete deposit overview metrics ([#958](https://github.com/TurtleOld/hasta-la-vista-money/issues/958)) ([35ac456](https://github.com/TurtleOld/hasta-la-vista-money/commit/35ac45606d147a46fefc9805fd5a004bfc8e8163))
* **finance_account:** convert production account to deposit ([#940](https://github.com/TurtleOld/hasta-la-vista-money/issues/940)) ([d51fb16](https://github.com/TurtleOld/hasta-la-vista-money/commit/d51fb16ac549b1387536bdfa0b79f25d450cdbc2))
* **finance_account:** implement bank directory for accounts and deposits ([#947](https://github.com/TurtleOld/hasta-la-vista-money/issues/947)) ([2384c1a](https://github.com/TurtleOld/hasta-la-vista-money/commit/2384c1a76763b7e100277bb66275fe3c6dd9ceb7))
* **finance_account:** record deposit opening principal ([#939](https://github.com/TurtleOld/hasta-la-vista-money/issues/939)) ([631c0d8](https://github.com/TurtleOld/hasta-la-vista-money/commit/631c0d8a32d1d3850dded90083e7233a75a810df))
* **finance_account:** redesign finances and improve search ([#920](https://github.com/TurtleOld/hasta-la-vista-money/issues/920)) ([b4d91ce](https://github.com/TurtleOld/hasta-la-vista-money/commit/b4d91ce1a469881074c49bf31d6f757e828ecb0e))
* **finance_account:** renew matured deposit terms ([#954](https://github.com/TurtleOld/hasta-la-vista-money/issues/954)) ([c65d935](https://github.com/TurtleOld/hasta-la-vista-money/commit/c65d935d52319e18766e52720893efa7584fded6))
* **finance_account:** reverse confirmed deposit events ([#956](https://github.com/TurtleOld/hasta-la-vista-money/issues/956)) ([a981d56](https://github.com/TurtleOld/hasta-la-vista-money/commit/a981d569f03fb75f9d8b19a6d2456c542e4c7614))
* **finance_account:** support early deposit closure ([#955](https://github.com/TurtleOld/hasta-la-vista-money/issues/955)) ([a59a7e2](https://github.com/TurtleOld/hasta-la-vista-money/commit/a59a7e2857609e2a20a1371060497b52d4a78a80))
* **finance_account:** support interest payout destinations ([#952](https://github.com/TurtleOld/hasta-la-vista-money/issues/952)) ([93dd055](https://github.com/TurtleOld/hasta-la-vista-money/commit/93dd0559a29ba478faade1933877551f7942fafb))
* **users:** add statement reconciliation history ([#918](https://github.com/TurtleOld/hasta-la-vista-money/issues/918)) ([4daa2db](https://github.com/TurtleOld/hasta-la-vista-money/commit/4daa2db64adc7b2cfbb2a9284540829dc0cde145))


### Bug Fixes

* **deposits:** allow exceptional withdrawal and recalculate forecast ([#965](https://github.com/TurtleOld/hasta-la-vista-money/issues/965)) ([d72b210](https://github.com/TurtleOld/hasta-la-vista-money/commit/d72b2101dfdd7773c89235eeb01363c7f660fe46))
* **deposits:** fix form field rendering and deposit card styling ([#951](https://github.com/TurtleOld/hasta-la-vista-money/issues/951)) ([6302a6a](https://github.com/TurtleOld/hasta-la-vista-money/commit/6302a6a14def5372847a334e5d09cdeb74226965))
* **finance_account:** block deposit account bypass in transaction, transfer and receipt workflows ([#964](https://github.com/TurtleOld/hasta-la-vista-money/issues/964)) ([d845bb5](https://github.com/TurtleOld/hasta-la-vista-money/commit/d845bb59c60ebb65d544cc06a5e191e91161b3f5))

## [2.11.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.10.1...v2.11.0) (2026-08-01)


### Features

* **users:** add statement reconciliation history ([#916](https://github.com/TurtleOld/hasta-la-vista-money/issues/916)) ([40369a7](https://github.com/TurtleOld/hasta-la-vista-money/commit/40369a788d688bfec1aed205f2bbf858f2cd678f))
* **users:** complete partial statement import ([#915](https://github.com/TurtleOld/hasta-la-vista-money/issues/915)) ([cd36926](https://github.com/TurtleOld/hasta-la-vista-money/commit/cd36926373a0479c68358bdfb9a37aa5150e02db))
* **users:** complete statement reconciliation lifecycle ([#917](https://github.com/TurtleOld/hasta-la-vista-money/issues/917)) ([0043ff9](https://github.com/TurtleOld/hasta-la-vista-money/commit/0043ff9e2940a51dca48fe8a8f5d51af395d39b3))
* **users:** handle ambiguous statement matches ([#914](https://github.com/TurtleOld/hasta-la-vista-money/issues/914)) ([686db83](https://github.com/TurtleOld/hasta-la-vista-money/commit/686db836fe29b720a15504b675683e2e2a7ba411))
* **users:** reconcile probable statement duplicate ([#913](https://github.com/TurtleOld/hasta-la-vista-money/issues/913)) ([57fab14](https://github.com/TurtleOld/hasta-la-vista-money/commit/57fab14f5e143f8bbabdc2f7fd4d889938be8d4e))


### Bug Fixes

* **reports:** correct financial aggregation precision ([#903](https://github.com/TurtleOld/hasta-la-vista-money/issues/903)) ([edab4f0](https://github.com/TurtleOld/hasta-la-vista-money/commit/edab4f0e0ebbca7aca9ef4e08b7a28a3b12d8d08))

## [2.10.1](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.10.0...v2.10.1) (2026-07-26)


### Bug Fixes

* **receipts:** prevent delete errors and preserve dark theme ([#899](https://github.com/TurtleOld/hasta-la-vista-money/issues/899)) ([e673e82](https://github.com/TurtleOld/hasta-la-vista-money/commit/e673e82b7d3da76fd96e39dd373d9e065ad8c55c))

## [2.10.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.9.0...v2.10.0) (2026-07-26)


### Features

* **users:** add Ozon statement import ([#897](https://github.com/TurtleOld/hasta-la-vista-money/issues/897)) ([bea3704](https://github.com/TurtleOld/hasta-la-vista-money/commit/bea3704dead9105c2816b18402115adf689df5a5))


### Bug Fixes

* **deps:** update dependency django to v6.0.7 ([#893](https://github.com/TurtleOld/hasta-la-vista-money/issues/893)) ([719c84e](https://github.com/TurtleOld/hasta-la-vista-money/commit/719c84e946d806e9c49d5756ae9440bb7c47824e))

## [2.9.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.8.1...v2.9.0) (2026-07-12)


### Features

* **finance_account:** remember accounts from last transfer ([#889](https://github.com/TurtleOld/hasta-la-vista-money/issues/889)) ([474362c](https://github.com/TurtleOld/hasta-la-vista-money/commit/474362cd588d321f820848f69ed024622d7783c9))
* **receipts:** improve paper qr scanning with zxing wasm ([#890](https://github.com/TurtleOld/hasta-la-vista-money/issues/890)) ([acb669b](https://github.com/TurtleOld/hasta-la-vista-money/commit/acb669b398bf14cee8119f56bf5ca9ed61de4a89))


### Bug Fixes

* **transactions:** use current date when copying operations ([#887](https://github.com/TurtleOld/hasta-la-vista-money/issues/887)) ([53ef821](https://github.com/TurtleOld/hasta-la-vista-money/commit/53ef82181a3d0c2e2b6b624a8f452821c9fce661))

## [2.8.1](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.8.0...v2.8.1) (2026-07-11)


### Bug Fixes

* **finance_account:** make balance updates atomic ([#885](https://github.com/TurtleOld/hasta-la-vista-money/issues/885)) ([02f7c78](https://github.com/TurtleOld/hasta-la-vista-money/commit/02f7c78e57233d121e924bc67557e19e1925f16f))

## [2.8.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.7.2...v2.8.0) (2026-07-04)


### Features

* **finance_account:** add category search with autocomplete in operation form ([#876](https://github.com/TurtleOld/hasta-la-vista-money/issues/876)) ([842d822](https://github.com/TurtleOld/hasta-la-vista-money/commit/842d8228fefd96d4f0b04b85dd3c5b3c45c982be))


### Bug Fixes

* **theme:** hide dismissed message toast so it stops blocking clicks ([#877](https://github.com/TurtleOld/hasta-la-vista-money/issues/877)) ([b8ba2c9](https://github.com/TurtleOld/hasta-la-vista-money/commit/b8ba2c909e79742e882048098e4d3b70b86eb115))
* **transactions:** auto-advance to minutes after typing hours in datetime picker ([#879](https://github.com/TurtleOld/hasta-la-vista-money/issues/879)) ([599d426](https://github.com/TurtleOld/hasta-la-vista-money/commit/599d426c8d4c377f314d250e304159b333b9bb93))

## [2.7.2](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.7.1...v2.7.2) (2026-07-04)


### Bug Fixes

* **receipts:** set standard 1x camera zoom for QR scanning ([#874](https://github.com/TurtleOld/hasta-la-vista-money/issues/874)) ([0e8a0db](https://github.com/TurtleOld/hasta-la-vista-money/commit/0e8a0dbe289b2fc0b7fce82bd818f1beea0cd259))

## [2.7.1](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.7.0...v2.7.1) (2026-07-02)


### Bug Fixes

* **receipts:** improve camera autofocus for QR scanning on paper receipts ([#872](https://github.com/TurtleOld/hasta-la-vista-money/issues/872)) ([fa3b70e](https://github.com/TurtleOld/hasta-la-vista-money/commit/fa3b70e385ade5c74c890b37792d27fe47acdaa6))

## [2.7.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.6.0...v2.7.0) (2026-07-01)


### Features

* **finance_account:** floating preview sidebar, previous month filter, camera error fix ([#870](https://github.com/TurtleOld/hasta-la-vista-money/issues/870)) ([b36e02d](https://github.com/TurtleOld/hasta-la-vista-money/commit/b36e02dfeb178d767b050c0c4a786a482526ea57))

## [2.6.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.5.0...v2.6.0) (2026-07-01)


### Features

* **receipts:** add mobile camera QR scanning for receipt upload ([#868](https://github.com/TurtleOld/hasta-la-vista-money/issues/868)) ([45c06ab](https://github.com/TurtleOld/hasta-la-vista-money/commit/45c06ab16d5242ef2a1d322df8300a585b66ad40))

## [2.5.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.4.1...v2.5.0) (2026-06-21)


### Features

* **users:** balance reconciliation — LLM categorization and statement verification ([#861](https://github.com/TurtleOld/hasta-la-vista-money/issues/861)) ([41d591c](https://github.com/TurtleOld/hasta-la-vista-money/commit/41d591c43bc362665958b64a2653d5267d855e79))


### Bug Fixes

* env vars, copy redirect, datetime defaults, mobile receipt preview ([#863](https://github.com/TurtleOld/hasta-la-vista-money/issues/863)) ([81c3742](https://github.com/TurtleOld/hasta-la-vista-money/commit/81c3742177009b8f0f7ade08ca98662b1040f278))

## [2.4.1](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.4.0...v2.4.1) (2026-06-08)


### Bug Fixes

* **finance_account:** lock transfer row on delete ([#855](https://github.com/TurtleOld/hasta-la-vista-money/issues/855)) ([5311ae9](https://github.com/TurtleOld/hasta-la-vista-money/commit/5311ae9fb24e1b5bf377218c91f874588443d03d))

## [2.4.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.3.1...v2.4.0) (2026-06-08)


### Features

* **finance_account:** show and delete transfers ([#853](https://github.com/TurtleOld/hasta-la-vista-money/issues/853)) ([6b03451](https://github.com/TurtleOld/hasta-la-vista-money/commit/6b03451415822b34d0ef4f8940b24a54934c5009))


### Bug Fixes

* **deps:** update dependency django to v6.0.6 ([#852](https://github.com/TurtleOld/hasta-la-vista-money/issues/852)) ([cf71dd8](https://github.com/TurtleOld/hasta-la-vista-money/commit/cf71dd8eee6c0bf80eb67f3391d272601c3a5959))

## [2.3.1](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.3.0...v2.3.1) (2026-06-04)


### Bug Fixes

* correct transactions static mobile layout ([#847](https://github.com/TurtleOld/hasta-la-vista-money/issues/847)) ([5fd05ef](https://github.com/TurtleOld/hasta-la-vista-money/commit/5fd05efa42b08df19b1eaecabef6e55e7844a7c8))

## [2.3.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.2.0...v2.3.0) (2026-06-03)


### Features

* **users:** add expires_at to FamilyInvite model ([#843](https://github.com/TurtleOld/hasta-la-vista-money/issues/843)) ([0ab004a](https://github.com/TurtleOld/hasta-la-vista-money/commit/0ab004a4bb5efd24d9d7c3926018ad49aa69f689))


### Documentation

* **readme:** refresh project overview and documentation links ([83640d2](https://github.com/TurtleOld/hasta-la-vista-money/commit/83640d29e496562ab06a8ed4c82bc7b8be781af4))
* **readme:** refresh project overview and documentation links ([6706f8f](https://github.com/TurtleOld/hasta-la-vista-money/commit/6706f8fc41fedc60ac88897386d03f95b520bd30))

## [2.2.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.1.1...v2.2.0) (2026-06-02)


### Features

* **system:** enrich audit log with object names and human-readable field labels ([4c8a5ba](https://github.com/TurtleOld/hasta-la-vista-money/commit/4c8a5bacd5946dca7ec0da1764b900f79120c797))


### Bug Fixes

* **receipts:** apply refund to balance for return receipt operation types ([30a4e6a](https://github.com/TurtleOld/hasta-la-vista-money/commit/30a4e6add610a69c2a7bf8af70fd491c9b82ed01))


### Documentation

* **agents:** update AGENTS.md ([29ccdc4](https://github.com/TurtleOld/hasta-la-vista-money/commit/29ccdc4b37d7efcce502ada442fe16b067bef570))

## [2.1.1](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.1.0...v2.1.1) (2026-06-02)


### Bug Fixes

* **finances:** fix E501 line too long in _pre_period_debt_for_card docstring ([ae9488f](https://github.com/TurtleOld/hasta-la-vista-money/commit/ae9488fcdd3d72cefcae113d45964def894deb83))
* **finances:** include income repayments and pre-period debt in credit card payment schedule ([b11dd2c](https://github.com/TurtleOld/hasta-la-vista-money/commit/b11dd2c9e615d425e3a198fd9e3ed247bdbc6b41))
* **finances:** include income repayments and pre-period debt in credit card payment schedule ([f3534cc](https://github.com/TurtleOld/hasta-la-vista-money/commit/f3534cc2075a2ac48606851cbbf5ce64113ce4a0))

## [2.1.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v2.0.0...v2.1.0) (2026-06-01)


### Features

* **api:** integrate login rate throttling into token obtain view ([8894a57](https://github.com/TurtleOld/hasta-la-vista-money/commit/8894a57f5e2a9df72e1b7fd034b2edd695afd708))
* **api:** integrate login rate throttling into token obtain view ([d88894a](https://github.com/TurtleOld/hasta-la-vista-money/commit/d88894a69783bcd86233e29a3f8415932d485c4a))
* **receipts:** improve pending receipt validation ([e1f0e4a](https://github.com/TurtleOld/hasta-la-vista-money/commit/e1f0e4a2d66669512dc14ce523b6229b8537525b))
* **receipts:** show pending receipt warnings ([f91b1a0](https://github.com/TurtleOld/hasta-la-vista-money/commit/f91b1a088e17a06941914b3c98ccfc2a23765424))


### Bug Fixes

* **sberbank:** correct grace period debt calculation ([2c3a63a](https://github.com/TurtleOld/hasta-la-vista-money/commit/2c3a63aaca2f89a7d0f89f63c9c199f0ccdf0a09))
* **sberbank:** correct grace period debt calculation ([70d05a9](https://github.com/TurtleOld/hasta-la-vista-money/commit/70d05a9d7377fa64d20089a96148b7ee29111289))

## [2.0.0](https://github.com/TurtleOld/hasta-la-vista-money/compare/v1.10.0...v2.0.0) (2026-05-31)


### ⚠ BREAKING CHANGES

* **users:** default group filter semantics changed to 'my' (only own accounts) which may affect URLs, saved filters, or dashboard defaults.
* **receipt-inference:** The receipt-llm service and all LLAMA-related environment variables are removed. Applications must configure RECEIPT_INFERENCE_BACKEND to 'paddleocr_vl' and adjust accordingly.
* **inference:** Updated prompt expectations may require adjustments in LLM response handling.

### Features

* **accounts:** redesign accounts dashboard with hero, swipe cards & quick add ([cd1071d](https://github.com/TurtleOld/hasta-la-vista-money/commit/cd1071ddafc335f7a2972b18b950f7cf14c32da7))
* **accounts:** show credit debt in account hero ([dcbd25f](https://github.com/TurtleOld/hasta-la-vista-money/commit/dcbd25f3a4f03e3c4147a48a8a7b33aee6aec927))
* **accounts:** show credit debt in account hero ([2e6eff9](https://github.com/TurtleOld/hasta-la-vista-money/commit/2e6eff9e65b3749a9b3feef35a0c7e8de50128a3))
* add health checks and audit log ([8eea671](https://github.com/TurtleOld/hasta-la-vista-money/commit/8eea6711a866725bb3ae7c04e4ac3cc1af828a73))
* add health checks and audit log ([d404741](https://github.com/TurtleOld/hasta-la-vista-money/commit/d40474190c070e097eec7b816f70ed7812eed110))
* **api:** report runtime dependency status in readiness checks ([1275154](https://github.com/TurtleOld/hasta-la-vista-money/commit/1275154193f6cf33188a78e99eddb3be5c8ee571))
* **auth:** redesign login & registration with design tokens ([b057676](https://github.com/TurtleOld/hasta-la-vista-money/commit/b057676dfad2c8618300c7c166186f94aff8dd7a))
* **auth:** redesign login & registration with design tokens ([8c1f100](https://github.com/TurtleOld/hasta-la-vista-money/commit/8c1f1002354c5dc4ce0c62b1bdeced2b0b7a953f))
* **budget:** add family budget scope ([8a63a67](https://github.com/TurtleOld/hasta-la-vista-money/commit/8a63a677a5633135865539dbc4ad0d258b546a32))
* **budget:** add limits and htmx planning tables ([f70a70a](https://github.com/TurtleOld/hasta-la-vista-money/commit/f70a70a0826cb64da73c6796c0d3cdc813912750))
* **budget:** add limits and htmx planning tables ([9299ea0](https://github.com/TurtleOld/hasta-la-vista-money/commit/9299ea0255ed7b0e40dc3aa774b6d9850a7f9d4f))
* **config:** add environment variables for receipt inference settings ([7f7ecb3](https://github.com/TurtleOld/hasta-la-vista-money/commit/7f7ecb301bbcf7ea6e120e255a29645799c64738))
* **config:** add environment variables for receipt inference settings ([12d04c7](https://github.com/TurtleOld/hasta-la-vista-money/commit/12d04c7646f279b2a50ed4feb0ebdbc753ce41c8))
* **config:** add LLAMA_READINESS_REQUIRED toggle for flexible LLM deployment ([6aefba6](https://github.com/TurtleOld/hasta-la-vista-money/commit/6aefba6afbcf26546b5d6771495c21fc0e0e09e5))
* **config:** add OCR readiness toggle for flexible deployment ([e1e9a18](https://github.com/TurtleOld/hasta-la-vista-money/commit/e1e9a181e9a900e11c8a7e4a242c261868322ae4))
* **date-picker:** integrate Flatpickr for date and datetime inputs ([130ce08](https://github.com/TurtleOld/hasta-la-vista-money/commit/130ce08d11301d9768fd5b0fdecaf6d8bd59d81b))
* **finances:** add combined category management ([e113267](https://github.com/TurtleOld/hasta-la-vista-money/commit/e113267184aa9f817c16a7d435d72320b8093f1f))
* **finances:** add combined finances page with composer form ([c29197b](https://github.com/TurtleOld/hasta-la-vista-money/commit/c29197b535ca6e0d743141260e48ed6ee9b63bb8))
* **finances:** add inline category editing in tree ([c143e58](https://github.com/TurtleOld/hasta-la-vista-money/commit/c143e58caba192b56616a443fec3684c83539c84))
* **finances:** add inline category editing in tree ([bce72f1](https://github.com/TurtleOld/hasta-la-vista-money/commit/bce72f11fe3360774d7b78885b9b4e2b4df11bee))
* **finances:** add save and add another composer action ([5b989df](https://github.com/TurtleOld/hasta-la-vista-money/commit/5b989df0d3face43564e3e56697a8faa2b3a33f0))
* **finances:** add Категории link to operations toolbar ([ec2f1c3](https://github.com/TurtleOld/hasta-la-vista-money/commit/ec2f1c389a6a5029c148c172f48c641352967204))
* **finances:** add Категории link to operations toolbar ([89b28d2](https://github.com/TurtleOld/hasta-la-vista-money/commit/89b28d2c72d1878082739779ee98f13c2f8e2676))
* **finances:** migrate heavy list interactions to HTMX ([9d3cd92](https://github.com/TurtleOld/hasta-la-vista-money/commit/9d3cd92584795ac3c776018e91e73a1fe6be2dee))
* **finances:** migrate heavy list interactions to HTMX ([fff3d54](https://github.com/TurtleOld/hasta-la-vista-money/commit/fff3d54abafa92612ac96f098b6d67277ad124ed))
* **forms:** add default transfer account selection ([62c1af2](https://github.com/TurtleOld/hasta-la-vista-money/commit/62c1af25bb45a81e8f9276f7df2d72e466deba56))
* **forms:** improve transfer account selectors ([88dc96f](https://github.com/TurtleOld/hasta-la-vista-money/commit/88dc96fcf36bb1aca4d6d5302c0bfbc25426105c))
* **inference:** enhance JSON extraction from LLM responses ([1a86ce5](https://github.com/TurtleOld/hasta-la-vista-money/commit/1a86ce5dba1a7eeca2ee9b3db879ecf9cc88fdd8))
* **inference:** enhance JSON extraction from LLM responses ([b4763b3](https://github.com/TurtleOld/hasta-la-vista-money/commit/b4763b34e19df273d1a3e0b656d3831a7ce70e9f))
* **js:** replace vanilla JS UI patterns with Alpine.js ([0c4404e](https://github.com/TurtleOld/hasta-la-vista-money/commit/0c4404e1711b3a342c311e47b28cac8dc4b96750))
* **js:** replace vanilla JS UI patterns with Alpine.js ([887c178](https://github.com/TurtleOld/hasta-la-vista-money/commit/887c178afd40b5cd3a49558b5a71e8cdfb50fda9))
* **js:** split page-specific scripts into esbuild entry points ([2f8eb36](https://github.com/TurtleOld/hasta-la-vista-money/commit/2f8eb361d275f5a2ecc2107f95cf0d7bc3e96355))
* **loan:** align styling with app tokens ([b8f4237](https://github.com/TurtleOld/hasta-la-vista-money/commit/b8f42376a8236a17a9a51878bc03a73a70b0756d))
* **loan:** align styling with app tokens ([2e8c3a3](https://github.com/TurtleOld/hasta-la-vista-money/commit/2e8c3a380beec5df6a060c227403fd2afe20b3da))
* **normalizer:** add marketplace seller name corrections ([88ca1fb](https://github.com/TurtleOld/hasta-la-vista-money/commit/88ca1fbe13251b81f8a497d01bd575c25225fb63))
* **pwa:** add offline support and swipe actions ([50e2554](https://github.com/TurtleOld/hasta-la-vista-money/commit/50e2554c026bbcae68d8b385e2a1342ddcc8c292))
* **pwa:** add offline support and swipe actions ([1f426f4](https://github.com/TurtleOld/hasta-la-vista-money/commit/1f426f453a05c22cd5ff1e12d768eb7b8b548e33))
* **receipt-inference:** add configurable PaddleOCR runtime support ([050b7be](https://github.com/TurtleOld/hasta-la-vista-money/commit/050b7be2cd6e1a11fc00133622f8eabf1695bc2e))
* **receipt-inference:** enable configurable model alias for llama server and improve error handling ([184c4f1](https://github.com/TurtleOld/hasta-la-vista-money/commit/184c4f1e5888434fd543808ef92e5d87fa21afb7))
* **receipt-inference:** enable configurable model alias for llama server and improve error handling ([7806974](https://github.com/TurtleOld/hasta-la-vista-money/commit/7806974786a110e8b3af8c71bffb1fd50b56f83e))
* **receipt-inference:** implement receipt parsing pipeline with OCR override ([63ca311](https://github.com/TurtleOld/hasta-la-vista-money/commit/63ca311de579dfbb46c74812bc4a1356bb4abad9))
* **receipt-inference:** introduce PaddleOCR-VL backend and remove Llama dependency ([8d17047](https://github.com/TurtleOld/hasta-la-vista-money/commit/8d17047bd8f9aac24075e8520bb8a61232195bef))
* **receipt-inference:** introduce PaddleOCR-VL backend and remove Llama dependency ([402498a](https://github.com/TurtleOld/hasta-la-vista-money/commit/402498aee3abeeab15532b91506e9586e79f4ace))
* **receipt:** handle uploaded receipt parse requests ([fad528a](https://github.com/TurtleOld/hasta-la-vista-money/commit/fad528a2b325e9a0ee9a3b2ddb45278b905d1a37))
* **receipts:** add pending receipt background lifecycle ([ca00f8c](https://github.com/TurtleOld/hasta-la-vista-money/commit/ca00f8c6ca3ac8297a3c5d4f9c888a9d858c4183))
* **receipts:** add receipt deletion service with account refund ([4de54cf](https://github.com/TurtleOld/hasta-la-vista-money/commit/4de54cfa92ae9e001240db6ed6c9f2ee6b9b7dac))
* **receipts:** add receipt deletion service with account refund ([fc87e21](https://github.com/TurtleOld/hasta-la-vista-money/commit/fc87e21e813081e65cfdb39299ebc3ca72a954ab))
* **receipts:** add receipt-inference client fallback ([47f068a](https://github.com/TurtleOld/hasta-la-vista-money/commit/47f068a2ed104e381a9d34a08d1e171f4c5cb7e4))
* **receipts:** add retail place field and display seller retail chip ([b863ed0](https://github.com/TurtleOld/hasta-la-vista-money/commit/b863ed0ade37ced5775cae8f3e7b02430d5f7f6b))
* **receipts:** add seller INN and simplify receipt inference ([19f10e9](https://github.com/TurtleOld/hasta-la-vista-money/commit/19f10e9b5a5f77a113096a3172c5c9f38584d521))
* **receipts:** add seller INN and simplify receipt inference ([c4f3eaa](https://github.com/TurtleOld/hasta-la-vista-money/commit/c4f3eaaa52821699bf946dd90ae6ba5abbb71b51))
* **receipts:** integrate FNS QR processing ([2a1b110](https://github.com/TurtleOld/hasta-la-vista-money/commit/2a1b11076fa53faafe8755a04ec16fcee458b961))
* **receipts:** merge text items and add placeholders in PaddleOCR ([a854049](https://github.com/TurtleOld/hasta-la-vista-money/commit/a854049618e2bd5dd7de01cff25538d006bc6c16))
* **receipts:** merge text items and add placeholders in PaddleOCR ([10ea799](https://github.com/TurtleOld/hasta-la-vista-money/commit/10ea7996272b555e2a2887f920c66f3e2f369d85))
* **receipts:** replace group dropdown with chips and add avg receipt stat ([1a96776](https://github.com/TurtleOld/hasta-la-vista-money/commit/1a96776af79107b32b1ddc135dd7ec8bd0a9e225))
* **receipts:** show pending image processing states ([c415efa](https://github.com/TurtleOld/hasta-la-vista-money/commit/c415efaa515a125e30ec03f062a59d9fc1d69834))
* **receipts:** validate parsed receipt payloads ([eadfa74](https://github.com/TurtleOld/hasta-la-vista-money/commit/eadfa748be6f9af78fea3c4fdc368ca9d73000c2))
* **receipts:** validate parsed receipt payloads ([a4609d9](https://github.com/TurtleOld/hasta-la-vista-money/commit/a4609d90cf0537a60097979453e9a86847036fe3))
* **reports:** improve dashboard analytics ([5cec927](https://github.com/TurtleOld/hasta-la-vista-money/commit/5cec9274729fed6f1fa558281c8b652869484833))
* **reports:** improve dashboard analytics ([e7b4b1f](https://github.com/TurtleOld/hasta-la-vista-money/commit/e7b4b1f7c4bd30d435bebd11bd4084ea4bbbb1f3))
* **security:** enhance content security policy by adding style-src URLs ([4424e4f](https://github.com/TurtleOld/hasta-la-vista-money/commit/4424e4f0e78bc0102ab2a6ad768a75c91e8a2bab))
* **security:** enhance content security policy by adding style-src URLs ([325e75d](https://github.com/TurtleOld/hasta-la-vista-money/commit/325e75dbd76da458d17e6785186ac8a2ed3b238c))
* **swipe-list:** enhance swipe functionality and update styles ([30c074a](https://github.com/TurtleOld/hasta-la-vista-money/commit/30c074add37b21c84b6ef44516fae6c0fa414662))
* **tests:** enhance service worker tests and update app bundle registration ([77dabe6](https://github.com/TurtleOld/hasta-la-vista-money/commit/77dabe6aa917ac975c8a168bdf9760f310f60c30))
* **theme:** add automatic theme mode ([b109ac6](https://github.com/TurtleOld/hasta-la-vista-money/commit/b109ac6c901c66f4fcd8cd7fa73841bb5f03e19a))
* **transactions:** add REST API endpoints ([3867640](https://github.com/TurtleOld/hasta-la-vista-money/commit/38676409808a05ba5d78733e0b49e81fe83dd3d1))
* **transactions:** add services, repositories, forms, DI container ([712b20a](https://github.com/TurtleOld/hasta-la-vista-money/commit/712b20a5ea0b0c8923c059589bbbe1d672f962da))
* **transactions:** add unified Transaction and Category models ([cb0f7f6](https://github.com/TurtleOld/hasta-la-vista-money/commit/cb0f7f65bc12c495bf7af24caec9b9b7d8113ce2))
* **transactions:** add unified Transaction and Category models ([170e1ba](https://github.com/TurtleOld/hasta-la-vista-money/commit/170e1ba0dc3b5474461fc7b6dbc465fc406c20cd))
* **transactions:** wire TransactionContainer into ApplicationContainer ([77ed4de](https://github.com/TurtleOld/hasta-la-vista-money/commit/77ed4de21e3cd210d401f606aec48baab7dc0add))
* **ui:** restyle profilepage ([641a25e](https://github.com/TurtleOld/hasta-la-vista-money/commit/641a25e024d1806c50a1fec69c03c6fbef97f01f))
* **users:** add family access workflow ([1e59244](https://github.com/TurtleOld/hasta-la-vista-money/commit/1e5924474f258f53728783d5aecc16d512226bd8))
* **users:** add statistics filters ([d51e918](https://github.com/TurtleOld/hasta-la-vista-money/commit/d51e9184efae6f8ac87b8b8044700a62421474b8))
* **users:** extend detailed statistics analytics ([abb09f4](https://github.com/TurtleOld/hasta-la-vista-money/commit/abb09f455a17f453495beeaec017615536d4ba88))
* **users:** restyle profile page ([4c24b1d](https://github.com/TurtleOld/hasta-la-vista-money/commit/4c24b1d7d1d7dea3ed963dead649321ed8c7b0ba))
* **users:** use family membership roles and member-based statistics ([27073c5](https://github.com/TurtleOld/hasta-la-vista-money/commit/27073c5aeb000705f7ac8af8ab3014cb1f433953))


### Bug Fixes

* **accounts:** make quick-add drawer actually open under CSP ([2d43ad0](https://github.com/TurtleOld/hasta-la-vista-money/commit/2d43ad0f8551b0f6c3188f1436f63a97490c3bbc))
* **accounts:** move quickAdd and toast state into Alpine.store ([a0413da](https://github.com/TurtleOld/hasta-la-vista-money/commit/a0413da2d8513482f1acb2ef14d960f9926bedf5))
* **accounts:** restore date picker for payment due date ([518d928](https://github.com/TurtleOld/hasta-la-vista-money/commit/518d9288a9dcbf5355474867581651488003d0ee))
* **accounts:** use inline expressions instead of getters in Alpine CSP templates ([949a4ca](https://github.com/TurtleOld/hasta-la-vista-money/commit/949a4ca3dd83177b0a566bc318d9bfc9a4969956))
* **balance-trend:** emit valid JSON for widget data attribute ([505e309](https://github.com/TurtleOld/hasta-la-vista-money/commit/505e309e1ad6cb8fc3f3934447d6b14d4c491506))
* **bank-statement:** correctly import all rows and dedupe on re-upload ([54e6f24](https://github.com/TurtleOld/hasta-la-vista-money/commit/54e6f24c5d6edd60228dd621f05019b3ed4fe5e1))
* **bank-statement:** correctly import all rows and dedupe on re-upload ([104ed49](https://github.com/TurtleOld/hasta-la-vista-money/commit/104ed49c1b1142eb72da39a4c73d0c7b9c90c5e0))
* **budget:** align budget migration index names ([b57b078](https://github.com/TurtleOld/hasta-la-vista-money/commit/b57b0789b1b909a19000da0700eb4d3d8f5a96ac))
* **budget:** include full month in limit progress ([70394a7](https://github.com/TurtleOld/hasta-la-vista-money/commit/70394a7d64babe7bf106e20d46e317bc4590d7df))
* **budget:** render month ranges via htmx ([f95910b](https://github.com/TurtleOld/hasta-la-vista-money/commit/f95910b87fdd90a98d7df2c5950a468c19518609))
* **ci:** configure redis access in money workflow ([ba517d1](https://github.com/TurtleOld/hasta-la-vista-money/commit/ba517d12e78f61f898e1e4c0cecd57dd1e043310))
* **ci:** harden production validation ([e2d66c7](https://github.com/TurtleOld/hasta-la-vista-money/commit/e2d66c73a8c2f8f01a8ff012354aeec097a90be0))
* **ci:** harden production validation ([eb3ba5c](https://github.com/TurtleOld/hasta-la-vista-money/commit/eb3ba5ce9dcbc77f778121cebb86005612a78691))
* **ci:** remove subprocess from migration rollback check ([d151ffc](https://github.com/TurtleOld/hasta-la-vista-money/commit/d151ffc9edf2c760731e08128e31ad8b5f5ce910))
* **ci:** swap connection settings for rollback checks ([63523ed](https://github.com/TurtleOld/hasta-la-vista-money/commit/63523edf9ee73f38f651e01a8946b8b7cb2f300d))
* **ci:** use isolated db wrapper for rollback checks ([9923dac](https://github.com/TurtleOld/hasta-la-vista-money/commit/9923dac0b723834e88b12355b9ab8b5a849dfbfa))
* **ci:** validate changed migrations in isolation ([bac6406](https://github.com/TurtleOld/hasta-la-vista-money/commit/bac6406690bcad75dad028d1a2451b64b7e7433a))
* **config:** pass django settings module to production services ([5e6659e](https://github.com/TurtleOld/hasta-la-vista-money/commit/5e6659e9a1b58bc7cfe74690881f94cdf9c75f91))
* **config:** unify host parsing and enable production csrf hsts ([1c3a03b](https://github.com/TurtleOld/hasta-la-vista-money/commit/1c3a03b8c0652c702f6580d0cd6949d39791ed58))
* **constants:** update date constants to use timezone-aware datetime ([034e519](https://github.com/TurtleOld/hasta-la-vista-money/commit/034e51999abddafa5db6618177a9ed76df9a0126))
* **core:** load site tour globally ([6a94c64](https://github.com/TurtleOld/hasta-la-vista-money/commit/6a94c64be0a803318c5be56db9f8f91fc7c0dad0))
* **dashboard:** adjust widget button text color ([80aa9f1](https://github.com/TurtleOld/hasta-la-vista-money/commit/80aa9f1bb2356cb0ac4851021c034ff2dff0a1c7))
* **dashboard:** adjust widget button text color ([7c75a40](https://github.com/TurtleOld/hasta-la-vista-money/commit/7c75a40df706dddaef158db0ce7a8f605c9938e8))
* **dashboard:** gate widget editing mode ([757cd48](https://github.com/TurtleOld/hasta-la-vista-money/commit/757cd4819fb5225be86f44397a5882c216a42346))
* **deps:** suppress Bandit test password findings ([7da342f](https://github.com/TurtleOld/hasta-la-vista-money/commit/7da342f4310079bde6629879ff3c86e43ec3023b))
* **deps:** suppress Bandit test password findings ([15c6914](https://github.com/TurtleOld/hasta-la-vista-money/commit/15c6914f4dd16b6a0a665b3310e76ad7b6c26657))
* **deps:** update dependency django to v6.0.4 ([#700](https://github.com/TurtleOld/hasta-la-vista-money/issues/700)) ([f2f9f09](https://github.com/TurtleOld/hasta-la-vista-money/commit/f2f9f09d0698efee085cf36b1f0ce7c206552677))
* **deps:** update dependency django to v6.0.5 ([1684871](https://github.com/TurtleOld/hasta-la-vista-money/commit/168487165adf966934a9fb44566e25c487e1e661))
* **deps:** update dependency django to v6.0.5 ([d0d3f84](https://github.com/TurtleOld/hasta-la-vista-money/commit/d0d3f842c98289b9568cee3900403a2048d385fb))
* **deps:** update dependency pygments to &gt;=2.20,&lt;2.21 ([99dc5e5](https://github.com/TurtleOld/hasta-la-vista-money/commit/99dc5e5ba127e737f4090f1f973279cb09a19e6a))
* **deps:** update dependency pygments to &gt;=2.20,&lt;2.21 ([6bd67a6](https://github.com/TurtleOld/hasta-la-vista-money/commit/6bd67a64aa3a379a175f7933ecdbf21aa09a6fc9))
* **finance_account:** return None for invalid filter dates ([76617e1](https://github.com/TurtleOld/hasta-la-vista-money/commit/76617e1b9be732a04b5b7b6ed1cb08102958b655))
* **finances:** apply pagination to day and category views ([18c0a10](https://github.com/TurtleOld/hasta-la-vista-money/commit/18c0a10f872f5e442c0e7c1a2472b85339eaa39c))
* **finances:** correct composer routing and category tree serialization ([cf026dc](https://github.com/TurtleOld/hasta-la-vista-money/commit/cf026dcd445716e978d9ad8533c6b42a1492552e))
* **finances:** standardize date inputs and remove extra focus chrome ([90fa8c3](https://github.com/TurtleOld/hasta-la-vista-money/commit/90fa8c3236d3e81c19b3520457f114970e99afb9))
* **finances:** standardize date inputs and remove extra focus chrome ([3741bc5](https://github.com/TurtleOld/hasta-la-vista-money/commit/3741bc5cca82bd3f377316720a71b4ea56a3d16a))
* **forms:** set default source account before selecting destination ([cabb2c2](https://github.com/TurtleOld/hasta-la-vista-money/commit/cabb2c23bbd1cec7011ee9b6adad51e04f01676a))
* **frontend:** sync tailwind forms lockfile ([ca3cdfe](https://github.com/TurtleOld/hasta-la-vista-money/commit/ca3cdfeed489ccd3c9df64a07f101d510d12d99c))
* keep receipts when seller is deleted ([f1db884](https://github.com/TurtleOld/hasta-la-vista-money/commit/f1db8840ac5eb4ebb5f1f760744b12092baf948d))
* keep receipts when seller is deleted ([f77fa88](https://github.com/TurtleOld/hasta-la-vista-money/commit/f77fa88e2b41f523fd028c94a7f100ad167de067))
* **lint:** resolve ruff violations in statistics ([b6c85a0](https://github.com/TurtleOld/hasta-la-vista-money/commit/b6c85a01f0dc79c8591efd9a75f5b2140aba727a))
* make receipt ai rate limit atomic ([9acc3d2](https://github.com/TurtleOld/hasta-la-vista-money/commit/9acc3d2924575f59d09e317ad4a440aafb0aeb0b))
* make receipt ai rate limit atomic ([23308a9](https://github.com/TurtleOld/hasta-la-vista-money/commit/23308a984694d07bc1ae4903d9028fdc6df5b178))
* **ocr:** set paddleocr device to cpu ([dfc5c6d](https://github.com/TurtleOld/hasta-la-vista-money/commit/dfc5c6d5f59417dfeb8c0bca26c4983aab03e01d))
* **ocr:** set paddleocr device to cpu ([6c114b1](https://github.com/TurtleOld/hasta-la-vista-money/commit/6c114b1420d778be0d996fdfc4d07986b221cee9))
* **receipts:** handle review balance validation ([b257e2e](https://github.com/TurtleOld/hasta-la-vista-money/commit/b257e2e5666fb21e4a6a47014b1f9ce38cd53af1))
* **receipts:** improve upload processing and finances integration ([215b086](https://github.com/TurtleOld/hasta-la-vista-money/commit/215b086af3932c653d984224545d47b7109882c5))
* **receipts:** improve upload processing and finances integration ([496e0ed](https://github.com/TurtleOld/hasta-la-vista-money/commit/496e0ed6d75c1e0a731ac8ec5d3f7258f5031cd2))
* **receipts:** increase inference timeout and provide actionable error messages ([cc83864](https://github.com/TurtleOld/hasta-la-vista-money/commit/cc83864a9f8022a70f4335d3e551a08b32d09e42))
* **receipts:** increase inference timeout and provide actionable error messages ([9100180](https://github.com/TurtleOld/hasta-la-vista-money/commit/9100180970b11e858c13b6cfa7d4ee968dded419))
* **receipts:** preserve product categories ([68f4033](https://github.com/TurtleOld/hasta-la-vista-money/commit/68f403323cbe077e52b05807f969ab48017949e6))
* **receipts:** prevent leaking internal exception details ([e7d9834](https://github.com/TurtleOld/hasta-la-vista-money/commit/e7d983442bf58438d3665f0d749f3090c6bc15d7))
* **receipts:** recover dropped first item in PaddleOCR-VL parsing ([8b0236d](https://github.com/TurtleOld/hasta-la-vista-money/commit/8b0236d5771baaef739dfcca0e34daaf3ef3639a))
* **receipts:** recover dropped first item in PaddleOCR-VL parsing ([8ab0ead](https://github.com/TurtleOld/hasta-la-vista-money/commit/8ab0ead289c38e2f499762d1ea344462f33e847f))
* **ui:** render chart only when data is present ([d1bb5b8](https://github.com/TurtleOld/hasta-la-vista-money/commit/d1bb5b8b57632b59e91fded1329c513a01e99bd8))


### Performance Improvements

* **backend:** configure paddleocr with mobile detection model and cpu optimizations ([f00b68b](https://github.com/TurtleOld/hasta-la-vista-money/commit/f00b68bdfd49329021e4b3a41191e97d729e36b4))
* **dashboard:** cache expensive analytics endpoints ([6c5d5c2](https://github.com/TurtleOld/hasta-la-vista-money/commit/6c5d5c292c05c026313ca66683dcfbd1da24b69d))
* **docker:** reduce default granian blocking threads ([43634b2](https://github.com/TurtleOld/hasta-la-vista-money/commit/43634b2274ea27e11f14e4600a954f9b627e63b6))
* **inference:** optimize resource usage and performance ([ff98963](https://github.com/TurtleOld/hasta-la-vista-money/commit/ff9896327d29d634f30081ae27eae9b4ec24933f))
* **infra:** extend timeouts and allocate more resources for receipt inference ([a27bf09](https://github.com/TurtleOld/hasta-la-vista-money/commit/a27bf098f0be9d32b1858dc4eae126eb1f62d480))
* **ocr:** optimize image preprocessing and enable configurable OCR models ([5eccc0e](https://github.com/TurtleOld/hasta-la-vista-money/commit/5eccc0e3ef6b1ec4379ebf5c52541737278ffbc2))
* **ocr:** optimize image preprocessing and enable configurable OCR models ([696a1da](https://github.com/TurtleOld/hasta-la-vista-money/commit/696a1da3c2ed3129a924604e8df82894047407cb))
* **receipt-inference:** enhance service reliability with healthchecks and connection retries ([c7d155f](https://github.com/TurtleOld/hasta-la-vista-money/commit/c7d155f22989c84fd6ffefeeab54f94249b5bb69))
* **receipt-inference:** optimize inference with increased threads, resources, and warmup ([09d47dc](https://github.com/TurtleOld/hasta-la-vista-money/commit/09d47dc21156608967e4f55237d75398beadd509))
* **receipt-inference:** optimize inference with increased threads, resources, and warmup ([b08f99c](https://github.com/TurtleOld/hasta-la-vista-money/commit/b08f99c712f8a6606511dd29e5aacdfc19b84b0f))


### Documentation

* clarify self-hosted production setup ([7acdc60](https://github.com/TurtleOld/hasta-la-vista-money/commit/7acdc600a9bf7def5796773a4b0b4e22804e095c))
* clarify self-hosted production setup ([778d213](https://github.com/TurtleOld/hasta-la-vista-money/commit/778d213e23434a2891a72d8f48cda349804a997c))
* document django testcase workflow ([5831381](https://github.com/TurtleOld/hasta-la-vista-money/commit/5831381cda4031502b9f4359afead060676bbe98))
* document JS build workflow and add make targets ([6555d32](https://github.com/TurtleOld/hasta-la-vista-money/commit/6555d32826711a01fe34afe28ceb55eb05f7f119))
* **readme:** add DeepWiki badge ([bbe16b8](https://github.com/TurtleOld/hasta-la-vista-money/commit/bbe16b8d53f8f0fcc4ec217cd69167f202232f00))
* **readme:** add DeepWiki badge and fix workflow file extension ([eca7c3c](https://github.com/TurtleOld/hasta-la-vista-money/commit/eca7c3c6dbc59870cab272bed06f632dc3894a5d))

## [1.9.0] - 2025-12-18

### 🎨 Миграция UI фреймворка

#### Tailwind CSS
- Полная миграция с Bootstrap на Tailwind CSS
- Обновлены все шаблоны модулей income и expense
- Переведены базовые шаблоны (base.html, header.html) на Tailwind CSS
- Интеграция crispy-tailwind для работы с формами
- Мобильное меню переведено на Tailwind без использования JavaScript (checkbox + peer)
- Обновлены страницы ошибок (404, 500) с улучшенным UI/UX
- Улучшены страницы входа и регистрации с использованием Tailwind CSS
- Удалены устаревшие SCSS селекторы после миграции

#### Улучшения UI/UX
- Улучшены toast сообщения с автоматическим скрытием
- Оптимизирована работа мобильного меню
- Улучшена адаптивность интерфейса
- Обновлен дизайн форм и кнопок

### 🔒 Улучшения безопасности

#### XSS защита
- Заменен `innerHTML` на безопасные DOM методы в `expense_table.js` и `income_table.js`
- Добавлен модуль `HTMLSanitizer` в `receipt_group_filter.js` для безопасной обработки HTML
- Улучшена безопасность загрузки внешних скриптов
- Улучшена валидация размера загрузок
- Исправлены предупреждения Codacy:
  - Variable Assigned to Object Injection Sink
  - Generic Object Injection Sink
- Предотвращены XSS уязвимости в рендеринге групп счетов

#### Безопасность JavaScript
- Улучшена безопасность работы с DOM элементами
- Добавлена валидация HTML перед парсингом
- Реализована изоляция HTML парсинга через Range API

### 🐛 Исправления ошибок

- Исправлен `cancel_url` в `IncomeCreateView` контексте
- Исправлена валидация окружения для локальной разработки с `DEBUG=False`
- Исправлены ошибки типизации (mypy)
- Исправлен тип возврата в `get_is_foreign` для устранения ошибок mypy

### 🔧 Улучшения

#### Производительность
- Оптимизация JavaScript: добавлен debounce для touch events
- Реализован lazy loading для скриптов
- Улучшена производительность загрузки страниц

#### Рефакторинг
- Обновлены формы и стили для Tailwind CSS
- Удалены неиспользуемые SCSS файлы
- Улучшена структура шаблонов
- Оптимизирована работа с мобильными карточками

### 📦 Обновления зависимостей

- Обновлены GitHub Actions workflows
- Обновления зависимостей через Renovate
- Обновлены версии инструментов в CI/CD

---

## [1.8.0] - 2025-01-27

### 🎉 Новые возможности

#### Дашборд и аналитика
- Добавлен интерактивный дашборд с настраиваемыми виджетами
- Реализована аналитика динамики и сравнение периодов
- Добавлена функция детального анализа (drill-down)
- Интеграция с ECharts для визуализации данных
- API endpoints для работы с виджетами дашборда

#### Мобильный интерфейс
- Добавлена нижняя навигационная панель для мобильных устройств
- Улучшена поддержка HTMX для динамических обновлений
- Добавлены частичные шаблоны для форм (partial templates)
- Реализован HTMXMixin для обработки HTMX запросов
- Улучшена адаптивность интерфейса

#### Обработка чеков
- Добавлена возможность обновления чеков с отслеживанием баланса
- Улучшена валидация API для работы с чеками
- Расширена функциональность импорта чеков

#### Кеширование и производительность
- Внедрено Redis кеширование для production окружения
- Оптимизированы запросы к базе данных (исправлены N+1 queries)
- Добавлено логирование медленных запросов
- Улучшена производительность входа в систему

#### API и документация
- Интеграция drf-spectacular для автоматической генерации OpenAPI документации
- Добавлена конфигурация API throttling
- Улучшена структура API endpoints
- Добавлена документация API в MkDocs

### 🔧 Улучшения

#### Архитектура
- Внедрена система Dependency Injection (dependency-injector)
- Добавлен слой репозиториев для абстракции доступа к данным
- Рефакторинг сервисов с использованием протоколов
- Улучшена модульность и тестируемость кода
- Централизована логика фильтрации по группам в AccountService

#### Безопасность
- Исправлены уязвимости XSS атак
- Добавлена защита от SSRF (безопасный метод _safeFetch)
- Исправлены проблемы с injection
- Улучшена JWT аутентификация для мобильных приложений
- Добавлен django-compressor для оптимизации статических файлов
- Интеграция security audit (pysentry-rs) в CI/CD
- Улучшена обработка HTML атрибутов в CompressorNonceMiddleware

#### База данных
- Добавлено поле `updated_at` в модель TimeStampedModel
- Добавлено поле `bank` в модель Account
- Добавлена миграция для DashboardWidget
- Улучшена работа с timezone в Django проекте
- Оптимизированы запросы с использованием select_related и prefetch_related

#### Типизация
- Включен strict mode для mypy
- Улучшена типизация во всех модулях
- Добавлены протоколы для сервисов с @runtime_checkable
- Исправлены циклические импорты
- Заменено использование .id на .pk для Django моделей

#### Тестирование
- Значительно расширено покрытие тестами
- Добавлены тесты для dashboard analytics
- Улучшены тесты аутентификации
- Добавлены тесты для middleware
- Стабилизированы тесты throttling
- Обновлены тесты для работы с DI

#### Docker и инфраструктура
- Добавлена поддержка non-privileged пользователя в Docker контейнерах
- Исправлены проблемы с правами доступа в production Dockerfile
- Улучшена конфигурация nginx
- Добавлены заголовки безопасности в nginx config
- Оптимизирована сборка Docker образов

#### Конфигурация
- Добавлена валидация переменных окружения
- Улучшена документация .env.example
- Добавлена поддержка timezone в настройках
- Улучшена конфигурация CORS
- Оптимизирована конфигурация сессий

### 🐛 Исправления ошибок

- Исправлена логика расчета балансов в дашборде
- Исправлена фильтрация по периоду в IncomeQuerySet
- Исправлено сохранение account при обновлении расхода
- Исправлена логика get_accounts_for_user_or_group
- Исправлена валидация AddAccountForm
- Исправлена ошибка сериализации генераторов в Redis
- Исправлены проблемы с timezone в Django проекте
- Исправлена обработка CheckableLazyObject в CompressorNonceMiddleware
- Исправлено экранирование специальных символов в base64 кодировании изображений
- Исправлены проблемы со статическими файлами в production

### 📦 Обновления зависимостей

- Django: 5.2.5 → 5.2.8
- dependency-injector: добавлен в зависимости
- django-redis: добавлен для кеширования
- django-compressor: добавлен для оптимизации статики
- drf-spectacular: добавлен для документации API
- Множество обновлений других пакетов через Renovate

### 🔄 Рефакторинг

- Рефакторинг всех сервисов для использования DI
- Вынесение магических чисел в константы
- Улучшение структуры кода и обработки ошибок
- Удаление дублирования кода (DRY принцип)
- Улучшение форматирования и организации импортов
- Рефакторинг форм через миксины для income/expense

### 📚 Документация

- Добавлена документация для users app
- Улучшена структура README
- Добавлена документация по кешированию
- Интеграция API документации в MkDocs
- Улучшена документация в коде (docstrings)

### ⚙️ Инфраструктура CI/CD

- Обновлены GitHub Actions workflows
- Добавлена проверка миграций в CI
- Интеграция security scanning
- Улучшена конфигурация pre-commit hooks
- Обновлены версии инструментов в CI

---

## [1.7.0] - Предыдущая версия

[Unreleased]: https://github.com/TurtleOld/hasta-la-vista-money/compare/v1.9.0...HEAD
[1.9.0]: https://github.com/TurtleOld/hasta-la-vista-money/compare/v1.8.0...v1.9.0
[1.8.0]: https://github.com/TurtleOld/hasta-la-vista-money/compare/v1.7.0...v1.8.0
[1.7.0]: https://github.com/TurtleOld/hasta-la-vista-money/releases/tag/v1.7.0
