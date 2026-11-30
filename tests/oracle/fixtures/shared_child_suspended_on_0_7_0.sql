BEGIN TRANSACTION;
CREATE TABLE "cluster_messages" (id INTEGER PRIMARY KEY, message_id TEXT, shard_id TEXT NOT NULL, entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, kind INTEGER NOT NULL, tag TEXT, payload TEXT, headers TEXT, trace_id TEXT, span_id TEXT, sampled BOOLEAN, processed BOOLEAN NOT NULL DEFAULT FALSE, request_id INTEGER NOT NULL, reply_id INTEGER, last_reply_id INTEGER, last_read TEXT, deliver_at INTEGER, UNIQUE (message_id));
INSERT INTO "cluster_messages" VALUES(253278717474766848,'Workflow/SharedUpgradeParent/165da71497b28ee178c23be0baeb2410/run/','default:167','Workflow/SharedUpgradeParent','165da71497b28ee178c23be0baeb2410',0,'run','{"name":"A"}','{}','a671bdb279b5faf0cc0cc62a90d5175e','46d63e84b315d051',1,1,253278717474766848,NULL,253278717588013056,'2026-11-30 21:59:11',NULL);
INSERT INTO "cluster_messages" VALUES(253278717558652928,'Workflow/SharedUpgradeChild/b1544ac1dc9b96b6b2da2c940bd43c7e/run/','default:215','Workflow/SharedUpgradeChild','b1544ac1dc9b96b6b2da2c940bd43c7e',0,'run','{"name":"shared","~effect/cluster/ClusterWorkflowEngine/payloadParentKey":{"workflowName":"SharedUpgradeParent","executionId":"165da71497b28ee178c23be0baeb2410"}}','{}','a671bdb279b5faf0cc0cc62a90d5175e','4e5f41ccd02ccd64',1,1,253278717558652928,NULL,253278717575430144,'2026-11-30 21:59:11',NULL);
INSERT INTO "cluster_messages" VALUES(253278717676093440,'Workflow/SharedUpgradeParent/372c20e3521b1a6c6dacce6fa8f31f1c/run/','default:199','Workflow/SharedUpgradeParent','372c20e3521b1a6c6dacce6fa8f31f1c',0,'run','{"name":"B"}','{}','7052163ff7bb93d0ad0b41f4374d6a66','3a02ff1f9509e3a5',1,1,253278717676093440,NULL,253278717701259264,'2026-11-30 21:59:11',NULL);
CREATE TABLE "cluster_migrations" (
  migration_id integer PRIMARY KEY NOT NULL,
  created_at datetime NOT NULL DEFAULT current_timestamp,
  name VARCHAR(255) NOT NULL
);
INSERT INTO "cluster_migrations" VALUES(1,'2026-11-30 21:59:11','create_tables');
INSERT INTO "cluster_migrations" VALUES(2,'2026-11-30 21:59:11','entity_type_size');
INSERT INTO "cluster_migrations" VALUES(3,'2026-11-30 21:59:11','pg_messages_rowid_index');
INSERT INTO "cluster_migrations" VALUES(4,'2026-11-30 21:59:11','exact_keys');
INSERT INTO "cluster_migrations" VALUES(5,'2026-11-30 21:59:11','mssql_lookup_indexes');
INSERT INTO "cluster_migrations" VALUES(6,'2026-11-30 21:59:11','retention_index');
CREATE TABLE "cluster_replies" (id INTEGER PRIMARY KEY, kind INTEGER, request_id INTEGER NOT NULL, payload TEXT NOT NULL, sequence INTEGER, acked BOOLEAN NOT NULL DEFAULT FALSE, UNIQUE (request_id, kind), UNIQUE (request_id, sequence));
INSERT INTO "cluster_replies" VALUES(253278717575430144,0,253278717558652928,'{"_tag":"Success","value":{"_tag":"Suspended"}}',NULL,0);
INSERT INTO "cluster_replies" VALUES(253278717588013056,0,253278717474766848,'{"_tag":"Success","value":{"_tag":"Suspended"}}',NULL,0);
INSERT INTO "cluster_replies" VALUES(253278717701259264,0,253278717676093440,'{"_tag":"Success","value":{"_tag":"Suspended"}}',NULL,0);
CREATE INDEX "cluster_messages_shard_idx" ON "cluster_messages" (shard_id, processed, last_read, deliver_at);
CREATE INDEX "cluster_messages_request_id_idx" ON "cluster_messages" (request_id);
CREATE INDEX "cluster_replies_request_lookup_idx" ON "cluster_replies" (request_id, kind, acked);
CREATE INDEX "cluster_messages_retention_idx" ON "cluster_messages" (entity_type, processed, last_reply_id);
COMMIT;
