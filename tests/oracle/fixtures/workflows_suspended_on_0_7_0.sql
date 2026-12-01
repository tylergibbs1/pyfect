BEGIN TRANSACTION;
CREATE TABLE "cluster_messages" (id INTEGER PRIMARY KEY, message_id TEXT, shard_id TEXT NOT NULL, entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, kind INTEGER NOT NULL, tag TEXT, payload TEXT, headers TEXT, trace_id TEXT, span_id TEXT, sampled BOOLEAN, processed BOOLEAN NOT NULL DEFAULT FALSE, request_id INTEGER NOT NULL, reply_id INTEGER, last_reply_id INTEGER, last_read TEXT, deliver_at INTEGER, UNIQUE (message_id));
INSERT INTO "cluster_messages" VALUES(253275373532348416,'Workflow/UpgradeParent/530720cba5532a2e3cc34285fbb6b5e4/run/','default:41','Workflow/UpgradeParent','530720cba5532a2e3cc34285fbb6b5e4',0,'run','{}','{}','9e659118b95e5f5a8984f273c37c6036','30bfee73b335816a',1,1,253275373532348416,NULL,253275373637206016,'2026-11-30 21:45:54',NULL);
INSERT INTO "cluster_messages" VALUES(253275373553319936,'Workflow/UpgradeParent/530720cba5532a2e3cc34285fbb6b5e4/activity/parent-before/1','default:41','Workflow/UpgradeParent','530720cba5532a2e3cc34285fbb6b5e4',0,'activity','{"name":"parent-before","attempt":1,"withTransaction":false}','{}','9e659118b95e5f5a8984f273c37c6036','e658545bda723463',1,1,253275373553319936,NULL,253275373561708544,'2026-11-30 21:45:54',NULL);
INSERT INTO "cluster_messages" VALUES(253275373574291456,'Workflow/UpgradeDetached/d77788c574eb3a13ff08dd8d00f8c01e/run/','default:142','Workflow/UpgradeDetached','d77788c574eb3a13ff08dd8d00f8c01e',0,'run','{"~effect/cluster/ClusterWorkflowEngine/payloadParentKey":{"workflowName":"UpgradeParent","executionId":"530720cba5532a2e3cc34285fbb6b5e4"}}','{}','9e659118b95e5f5a8984f273c37c6036','91f3ad8de256c66c',1,1,253275373574291456,NULL,253275373620428800,'2026-11-30 21:45:54',NULL);
INSERT INTO "cluster_messages" VALUES(253275373578485760,'Workflow/UpgradeChild/7d3f9dd7f613223aa8b25074a673cbc0/run/','default:190','Workflow/UpgradeChild','7d3f9dd7f613223aa8b25074a673cbc0',0,'run','{"~effect/cluster/ClusterWorkflowEngine/payloadParentKey":{"workflowName":"UpgradeParent","executionId":"530720cba5532a2e3cc34285fbb6b5e4"}}','{}','9e659118b95e5f5a8984f273c37c6036','2b33b332e35a92f4',1,1,253275373578485760,NULL,253275373624623104,'2026-11-30 21:45:54',NULL);
INSERT INTO "cluster_messages" VALUES(253275373595262976,'Workflow/UpgradeDetached/d77788c574eb3a13ff08dd8d00f8c01e/activity/detached-before/1','default:142','Workflow/UpgradeDetached','d77788c574eb3a13ff08dd8d00f8c01e',0,'activity','{"name":"detached-before","attempt":1,"withTransaction":false}','{}','9e659118b95e5f5a8984f273c37c6036','9d107257ab4986a6',1,1,253275373595262976,NULL,253275373607845888,'2026-11-30 21:45:54',NULL);
INSERT INTO "cluster_messages" VALUES(253275373599457280,'Workflow/UpgradeChild/7d3f9dd7f613223aa8b25074a673cbc0/activity/child-before/1','default:190','Workflow/UpgradeChild','7d3f9dd7f613223aa8b25074a673cbc0',0,'activity','{"name":"child-before","attempt":1,"withTransaction":false}','{}','9e659118b95e5f5a8984f273c37c6036','ae2417ef5d77d40b',1,1,253275373599457280,NULL,253275373607845889,'2026-11-30 21:45:54',NULL);
CREATE TABLE "cluster_migrations" (
  migration_id integer PRIMARY KEY NOT NULL,
  created_at datetime NOT NULL DEFAULT current_timestamp,
  name VARCHAR(255) NOT NULL
);
INSERT INTO "cluster_migrations" VALUES(1,'2026-11-30 21:45:54','create_tables');
INSERT INTO "cluster_migrations" VALUES(2,'2026-11-30 21:45:54','entity_type_size');
INSERT INTO "cluster_migrations" VALUES(3,'2026-11-30 21:45:54','pg_messages_rowid_index');
INSERT INTO "cluster_migrations" VALUES(4,'2026-11-30 21:45:54','exact_keys');
INSERT INTO "cluster_migrations" VALUES(5,'2026-11-30 21:45:54','mssql_lookup_indexes');
INSERT INTO "cluster_migrations" VALUES(6,'2026-11-30 21:45:54','retention_index');
CREATE TABLE "cluster_replies" (id INTEGER PRIMARY KEY, kind INTEGER, request_id INTEGER NOT NULL, payload TEXT NOT NULL, sequence INTEGER, acked BOOLEAN NOT NULL DEFAULT FALSE, UNIQUE (request_id, kind), UNIQUE (request_id, sequence));
INSERT INTO "cluster_replies" VALUES(253275373561708544,0,253275373553319936,'{"_tag":"Success","value":{"_tag":"Complete","exit":{"_tag":"Success","value":"parent-before"}}}',NULL,0);
INSERT INTO "cluster_replies" VALUES(253275373607845888,0,253275373595262976,'{"_tag":"Success","value":{"_tag":"Complete","exit":{"_tag":"Success","value":"detached-before"}}}',NULL,0);
INSERT INTO "cluster_replies" VALUES(253275373607845889,0,253275373599457280,'{"_tag":"Success","value":{"_tag":"Complete","exit":{"_tag":"Success","value":"child-before"}}}',NULL,0);
INSERT INTO "cluster_replies" VALUES(253275373620428800,0,253275373574291456,'{"_tag":"Success","value":{"_tag":"Suspended"}}',NULL,0);
INSERT INTO "cluster_replies" VALUES(253275373624623104,0,253275373578485760,'{"_tag":"Success","value":{"_tag":"Suspended"}}',NULL,0);
INSERT INTO "cluster_replies" VALUES(253275373637206016,0,253275373532348416,'{"_tag":"Success","value":{"_tag":"Suspended"}}',NULL,0);
CREATE INDEX "cluster_messages_shard_idx" ON "cluster_messages" (shard_id, processed, last_read, deliver_at);
CREATE INDEX "cluster_messages_request_id_idx" ON "cluster_messages" (request_id);
CREATE INDEX "cluster_replies_request_lookup_idx" ON "cluster_replies" (request_id, kind, acked);
CREATE INDEX "cluster_messages_retention_idx" ON "cluster_messages" (entity_type, processed, last_reply_id);
COMMIT;
