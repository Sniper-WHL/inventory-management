BEGIN TRANSACTION;
CREATE TABLE master_history (
                        id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL REFERENCES products(id),
                        operator TEXT NOT NULL, details TEXT NOT NULL, created_at TEXT NOT NULL
                    );
INSERT INTO "master_history" VALUES(1,1,'演示人员','新建商品：DEMO-001 / 示例过滤器 / F-100 / 件','2026-11-02 16:59:42');
INSERT INTO "master_history" VALUES(2,2,'演示人员','新建商品：DEMO-002 / 示例设备备件 / P-200 / 件','2026-11-02 16:59:42');
INSERT INTO "master_history" VALUES(3,3,'演示人员','新建商品：DEMO-003 / 示例硅胶软管 / T-12 / 米','2026-11-02 16:59:42');
INSERT INTO "master_history" VALUES(4,4,'演示人员','新建商品：DEMO-004 / 示例密封圈 / O-25 / 个','2026-11-02 16:59:42');
INSERT INTO "master_history" VALUES(5,5,'演示人员','新建商品：DEMO-005 / 示例一次性组件 / S-300 / 套','2026-11-02 16:59:42');
INSERT INTO "master_history" VALUES(6,6,'演示人员','新建商品：DEMO-006 / 示例检测接头 / C-06 / 个','2026-11-02 16:59:42');
INSERT INTO "master_history" VALUES(7,7,'演示人员','新建商品：DEMO-007 / 示例维修工具 / R-01 / 套','2026-11-02 16:59:42');
INSERT INTO "master_history" VALUES(8,8,'演示人员','新建商品：DEMO-008 / 示例取样瓶 / B-500 / 个','2026-11-02 16:59:42');
INSERT INTO "master_history" VALUES(9,9,'演示人员','新建商品：DEMO-DELETE-001 / 虚构待删除商品 /  / 件','2026-11-02 16:59:43');
INSERT INTO "master_history" VALUES(10,10,'演示人员','新建商品：DEMO-ARCHIVE-001 / 虚构已停用商品 /  / 件','2026-11-02 16:59:43');
INSERT INTO "master_history" VALUES(11,10,'演示人员','停用商品：演示停用与恢复','2026-11-02 16:59:43');
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT INTO "meta" VALUES('file_id','fcf86701-904e-4326-b669-7025da977b11');
INSERT INTO "meta" VALUES('created_at','2026-11-02 16:59:42');
INSERT INTO "meta" VALUES('change_count','23');
INSERT INTO "meta" VALUES('last_change','2026-11-02 16:59:43');
INSERT INTO "meta" VALUES('change_token','c6588ebb-76fc-4a9d-b9b3-6b50ff8c2526');
CREATE TABLE movements (
                        id INTEGER PRIMARY KEY, position_id INTEGER NOT NULL REFERENCES positions(id),
                        kind TEXT NOT NULL, reason TEXT NOT NULL, delta_milli INTEGER NOT NULL,
                        balance_milli INTEGER NOT NULL, operator TEXT NOT NULL,
                        counterparty TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL,
                        sku_snapshot TEXT NOT NULL, name_snapshot TEXT NOT NULL,
                        model_snapshot TEXT NOT NULL, unit_snapshot TEXT NOT NULL,
                        snapshot_origin TEXT NOT NULL DEFAULT 'captured'
                    );
INSERT INTO "movements" VALUES(1,1,'入库','期初盘点',36000,36000,'演示人员','','虚构示例','2026-11-02 16:59:42','DEMO-001','示例过滤器','F-100','件','captured');
INSERT INTO "movements" VALUES(2,2,'入库','期初盘点',3000,3000,'演示人员','','虚构示例','2026-11-02 16:59:42','DEMO-002','示例设备备件','P-200','件','captured');
INSERT INTO "movements" VALUES(3,3,'入库','期初盘点',58500,58500,'演示人员','','虚构示例','2026-11-02 16:59:42','DEMO-003','示例硅胶软管','T-12','米','captured');
INSERT INTO "movements" VALUES(4,4,'入库','期初盘点',24000,24000,'演示人员','','虚构示例','2026-11-02 16:59:42','DEMO-004','示例密封圈','O-25','个','captured');
INSERT INTO "movements" VALUES(5,5,'入库','期初盘点',4000,4000,'演示人员','','虚构示例','2026-11-02 16:59:42','DEMO-005','示例一次性组件','S-300','套','captured');
INSERT INTO "movements" VALUES(6,6,'入库','期初盘点',12000,12000,'演示人员','','虚构示例','2026-11-02 16:59:42','DEMO-006','示例检测接头','C-06','个','captured');
INSERT INTO "movements" VALUES(7,7,'入库','期初盘点',2000,2000,'演示人员','','虚构示例','2026-11-02 16:59:42','DEMO-007','示例维修工具','R-01','套','captured');
INSERT INTO "movements" VALUES(8,8,'入库','期初盘点',60000,60000,'演示人员','','虚构示例','2026-11-02 16:59:42','DEMO-008','示例取样瓶','B-500','个','captured');
INSERT INTO "movements" VALUES(9,1,'出库','销售发货',-3000,33000,'演示人员','虚构客户甲','演示出库','2026-11-02 16:59:42','DEMO-001','示例过滤器','F-100','件','captured');
INSERT INTO "movements" VALUES(10,1,'盘点调整','演示盘点',-1000,32000,'演示人员','','虚构差异','2026-11-02 16:59:42','DEMO-001','示例过滤器','F-100','件','captured');
INSERT INTO "movements" VALUES(11,9,'入库','期初盘点',1000,1000,'演示人员','','','2026-11-02 16:59:43','DEMO-ARCHIVE-001','虚构已停用商品','','件','captured');
INSERT INTO "movements" VALUES(12,9,'出库','其他出库',-1000,0,'演示人员','','','2026-11-02 16:59:43','DEMO-ARCHIVE-001','虚构已停用商品','','件','captured');
CREATE TABLE positions (
                        id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL REFERENCES products(id),
                        location TEXT NOT NULL, lot TEXT NOT NULL DEFAULT '', expiry TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL,
                        UNIQUE(product_id, location, lot, expiry, status)
                    );
INSERT INTO "positions" VALUES(1,1,'示例仓 A-01','DEMO-LOT-001','','可用');
INSERT INTO "positions" VALUES(2,2,'示例仓 A-02','DEMO-LOT-002','','可用');
INSERT INTO "positions" VALUES(3,3,'示例仓 A-03','DEMO-LOT-003','','可用');
INSERT INTO "positions" VALUES(4,4,'示例仓 B-04','DEMO-LOT-004','2026-11-20','可用');
INSERT INTO "positions" VALUES(5,5,'示例仓 B-05','DEMO-LOT-005','2026-10-28','可用');
INSERT INTO "positions" VALUES(6,6,'示例仓 B-06','DEMO-LOT-006','','待检');
INSERT INTO "positions" VALUES(7,7,'示例仓 C-07','DEMO-LOT-007','','损坏');
INSERT INTO "positions" VALUES(8,8,'示例仓 C-08','DEMO-LOT-008','','可用');
INSERT INTO "positions" VALUES(9,10,'演示仓','ARCHIVE-DEMO','','可用');
CREATE TABLE products (
                        id INTEGER PRIMARY KEY, sku TEXT NOT NULL UNIQUE COLLATE NOCASE,
                        name TEXT NOT NULL, model TEXT NOT NULL DEFAULT '', brand TEXT NOT NULL DEFAULT '',
                        category TEXT NOT NULL, unit TEXT NOT NULL, min_milli INTEGER NOT NULL DEFAULT 0,
                        notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
                        archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN (0,1))
                    );
INSERT INTO "products" VALUES(1,'DEMO-001','示例过滤器','F-100','虚构演示品牌','产品','件',10000,'虚构示例，勿用于真实库存','2026-11-02 16:59:42',0);
INSERT INTO "products" VALUES(2,'DEMO-002','示例设备备件','P-200','虚构演示品牌','备件','件',8000,'虚构示例，勿用于真实库存','2026-11-02 16:59:42',0);
INSERT INTO "products" VALUES(3,'DEMO-003','示例硅胶软管','T-12','虚构演示品牌','产品','米',20000,'虚构示例，勿用于真实库存','2026-11-02 16:59:42',0);
INSERT INTO "products" VALUES(4,'DEMO-004','示例密封圈','O-25','虚构演示品牌','备件','个',10000,'虚构示例，勿用于真实库存','2026-11-02 16:59:42',0);
INSERT INTO "products" VALUES(5,'DEMO-005','示例一次性组件','S-300','虚构演示品牌','样品','套',5000,'虚构示例，勿用于真实库存','2026-11-02 16:59:42',0);
INSERT INTO "products" VALUES(6,'DEMO-006','示例检测接头','C-06','虚构演示品牌','产品','个',0,'虚构示例，勿用于真实库存','2026-11-02 16:59:42',0);
INSERT INTO "products" VALUES(7,'DEMO-007','示例维修工具','R-01','虚构演示品牌','其他','套',0,'虚构示例，勿用于真实库存','2026-11-02 16:59:42',0);
INSERT INTO "products" VALUES(8,'DEMO-008','示例取样瓶','B-500','虚构演示品牌','样品','个',10000,'虚构示例，勿用于真实库存','2026-11-02 16:59:42',0);
INSERT INTO "products" VALUES(9,'DEMO-DELETE-001','虚构待删除商品','','','其他','件',0,'','2026-11-02 16:59:43',0);
INSERT INTO "products" VALUES(10,'DEMO-ARCHIVE-001','虚构已停用商品','','','其他','件',0,'','2026-11-02 16:59:43',1);
CREATE INDEX idx_positions_product ON positions(product_id);
CREATE INDEX idx_movements_position ON movements(position_id);
COMMIT;
PRAGMA application_id=1230392916;
PRAGMA user_version=3;
