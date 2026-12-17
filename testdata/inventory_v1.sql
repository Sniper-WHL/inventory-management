BEGIN TRANSACTION;
CREATE TABLE master_history (
                        id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL REFERENCES products(id),
                        operator TEXT NOT NULL, details TEXT NOT NULL, created_at TEXT NOT NULL
                    );
INSERT INTO "master_history" VALUES(1,1,'演示人员','新建商品：DEMO-001 / 示例过滤器 / F-100 / 件','2026-10-27 10:19:49');
INSERT INTO "master_history" VALUES(2,2,'演示人员','新建商品：DEMO-002 / 示例设备备件 / P-200 / 件','2026-10-27 10:19:49');
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT INTO "meta" VALUES('file_id','c58ec41a-f0cf-4615-a26c-6b57affccd28');
INSERT INTO "meta" VALUES('created_at','2026-10-27 10:19:49');
INSERT INTO "meta" VALUES('change_count','7');
INSERT INTO "meta" VALUES('last_change','2026-10-27 10:19:50');
INSERT INTO "meta" VALUES('change_token','a3799dfa-cf34-4f10-96cc-b45c468e9df3');
CREATE TABLE movements (
                        id INTEGER PRIMARY KEY, position_id INTEGER NOT NULL REFERENCES positions(id),
                        kind TEXT NOT NULL, reason TEXT NOT NULL, delta_milli INTEGER NOT NULL,
                        balance_milli INTEGER NOT NULL, operator TEXT NOT NULL,
                        counterparty TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL
                    );
INSERT INTO "movements" VALUES(1,1,'入库','期初盘点',20000,20000,'演示人员','','虚构示例','2026-10-27 10:19:49');
INSERT INTO "movements" VALUES(2,2,'入库','期初盘点',8000,8000,'演示人员','','虚构示例','2026-10-27 10:19:50');
INSERT INTO "movements" VALUES(3,1,'出库','销售发货',-3000,17000,'演示人员','示例客户','虚构示例','2026-10-27 10:19:50');
INSERT INTO "movements" VALUES(4,1,'出库','样品赠送',-2000,15000,'演示人员','示例客户','虚构示例','2026-10-27 10:19:50');
INSERT INTO "movements" VALUES(5,2,'出库','备件领用',-2000,6000,'演示人员','示例人员','虚构示例','2026-10-27 10:19:50');
CREATE TABLE positions (
                        id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL REFERENCES products(id),
                        location TEXT NOT NULL, lot TEXT NOT NULL DEFAULT '', expiry TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL,
                        UNIQUE(product_id, location, lot, expiry, status)
                    );
INSERT INTO "positions" VALUES(1,1,'示例仓 A-01','LOT-DEMO-A','2030-12-31','可用');
INSERT INTO "positions" VALUES(2,2,'示例仓 B-02','','','可用');
CREATE TABLE products (
                        id INTEGER PRIMARY KEY, sku TEXT NOT NULL UNIQUE COLLATE NOCASE,
                        name TEXT NOT NULL, model TEXT NOT NULL DEFAULT '', brand TEXT NOT NULL DEFAULT '',
                        category TEXT NOT NULL, unit TEXT NOT NULL, min_milli INTEGER NOT NULL DEFAULT 0,
                        notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
                    );
INSERT INTO "products" VALUES(1,'DEMO-001','示例过滤器','F-100','示例品牌','产品','件',5000,'','2026-10-27 10:19:49');
INSERT INTO "products" VALUES(2,'DEMO-002','示例设备备件','P-200','示例品牌','备件','件',8000,'','2026-10-27 10:19:49');
CREATE INDEX idx_positions_product ON positions(product_id);
CREATE INDEX idx_movements_position ON movements(position_id);
COMMIT;
PRAGMA application_id=1230392916;
PRAGMA user_version=1;
