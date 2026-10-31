-- Frozen baseline from commit 0c8378c; never regenerate from runtime metadata.

CREATE TABLE process_control (
	role VARCHAR(64) NOT NULL,
	desired_state VARCHAR(32) DEFAULT 'RUNNING' NOT NULL,
	revision INTEGER DEFAULT '1' NOT NULL,
	generation INTEGER DEFAULT '1' NOT NULL,
	completed_iterations BIGINT DEFAULT '0' NOT NULL,
	last_command_id VARCHAR(160),
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (role)
);

CREATE TABLE process_control_command (
	command_id VARCHAR(160) NOT NULL,
	role VARCHAR(64) NOT NULL,
	action VARCHAR(16) NOT NULL,
	actor_id VARCHAR(255) NOT NULL,
	idempotency_digest VARCHAR(71) NOT NULL,
	request_digest VARCHAR(71) NOT NULL,
	expected_revision INTEGER NOT NULL,
	rationale TEXT NOT NULL,
	outcome VARCHAR(32) NOT NULL,
	result_revision INTEGER NOT NULL,
	applied_generation INTEGER,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	applied_at TIMESTAMP WITH TIME ZONE,
	PRIMARY KEY (command_id),
	CONSTRAINT uq_process_command_idempotency UNIQUE (actor_id, idempotency_digest)
);

CREATE TABLE process_worker_snapshot (
	worker_id VARCHAR(255) NOT NULL,
	role VARCHAR(64) NOT NULL,
	generation INTEGER NOT NULL,
	process_id INTEGER NOT NULL,
	rss_bytes BIGINT,
	threads INTEGER,
	file_descriptors INTEGER,
	heartbeat_at TIMESTAMP WITH TIME ZONE NOT NULL,
	PRIMARY KEY (worker_id)
);

CREATE INDEX ix_process_worker_heartbeat ON process_worker_snapshot (heartbeat_at);

CREATE TABLE delivery_stream (
	stream_id VARCHAR(71) NOT NULL,
	recipient VARCHAR(64) NOT NULL,
	topic VARCHAR(255) NOT NULL,
	partition_key TEXT NOT NULL,
	last_sequence BIGINT DEFAULT '0' NOT NULL,
	last_digest VARCHAR(71) NOT NULL,
	PRIMARY KEY (stream_id)
);

CREATE TABLE delivery_archive (
	delivery_id VARCHAR(160) NOT NULL,
	stream_id VARCHAR(71) NOT NULL,
	sequence BIGINT NOT NULL,
	event_source VARCHAR(255) NOT NULL,
	event_id VARCHAR(160) NOT NULL,
	payload_digest VARCHAR(71) NOT NULL,
	source_digest VARCHAR(71),
	previous_digest VARCHAR(71) NOT NULL,
	chain_digest VARCHAR(71) NOT NULL,
	payload BYTEA NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (delivery_id),
	UNIQUE (stream_id, sequence),
	UNIQUE (stream_id, event_source, event_id)
);

CREATE TABLE delivery_state (
	delivery_id VARCHAR(160) NOT NULL,
	acknowledged_at TIMESTAMP WITH TIME ZONE,
	attempt INTEGER DEFAULT '0' NOT NULL,
	next_attempt_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	last_sent_at TIMESTAMP WITH TIME ZONE,
	error_code VARCHAR(64),
	PRIMARY KEY (delivery_id)
);

CREATE INDEX ix_delivery_state_next_attempt_at ON delivery_state (next_attempt_at);

CREATE TABLE delivery_received (
	delivery_id VARCHAR(160) NOT NULL,
	sender VARCHAR(64) NOT NULL,
	stream_id VARCHAR(71) NOT NULL,
	sequence BIGINT NOT NULL,
	chain_digest VARCHAR(71) NOT NULL,
	previous_digest VARCHAR(71) NOT NULL,
	payload BYTEA NOT NULL,
	committed_at TIMESTAMP WITH TIME ZONE,
	PRIMARY KEY (delivery_id),
	UNIQUE (sender, stream_id, sequence)
);

CREATE INDEX ix_delivery_received_pending ON delivery_received (stream_id, sequence) WHERE committed_at IS NULL;

CREATE TABLE delivery_control_outbox (
	event_id VARCHAR(160) NOT NULL,
	topic VARCHAR(255) NOT NULL,
	partition_key VARCHAR(71) NOT NULL,
	payload BYTEA NOT NULL,
	published_at TIMESTAMP WITH TIME ZONE,
	PRIMARY KEY (event_id)
);

CREATE INDEX ix_delivery_control_pending ON delivery_control_outbox (event_id) WHERE published_at IS NULL;

CREATE TABLE delivery_import_cursor (
	source_table VARCHAR(64) NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE NOT NULL,
	event_id VARCHAR(160) NOT NULL,
	missing_payloads BIGINT DEFAULT '0' NOT NULL,
	PRIMARY KEY (source_table)
);

CREATE TABLE delivery_import_entry (
	source_table VARCHAR(64) NOT NULL,
	event_id VARCHAR(160) NOT NULL,
	payload_missing INTEGER NOT NULL,
	PRIMARY KEY (source_table, event_id)
);

CREATE TABLE delivery_ack_receipt (
	event_id VARCHAR(160) NOT NULL,
	payload BYTEA NOT NULL,
	PRIMARY KEY (event_id)
);

CREATE TABLE delivery_receiver_state (
	stream_id VARCHAR(71) NOT NULL,
	next_attempt_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	error_code VARCHAR(64),
	PRIMARY KEY (stream_id)
);

CREATE TABLE delivery_quarantine (
	topic VARCHAR(255) NOT NULL,
	partition INTEGER NOT NULL,
	"offset" BIGINT NOT NULL,
	payload_digest VARCHAR(71) NOT NULL,
	payload BYTEA NOT NULL,
	error_code VARCHAR(64) NOT NULL,
	recorded_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (topic, partition, "offset")
);

CREATE TABLE delivery_item_count (
	delivery_id VARCHAR(160) NOT NULL,
	kind VARCHAR(32) NOT NULL,
	item_count BIGINT,
	received_at TIMESTAMP WITH TIME ZONE,
	PRIMARY KEY (delivery_id),
	CONSTRAINT ck_delivery_item_count_nonnegative CHECK (item_count >= 0)
);

CREATE TABLE delivery_incoming_count (
	delivery_id VARCHAR(160) NOT NULL,
	kind VARCHAR(32) NOT NULL,
	item_count BIGINT,
	PRIMARY KEY (delivery_id),
	CONSTRAINT ck_delivery_incoming_count_nonnegative CHECK (item_count >= 0)
);

CREATE TABLE zone_snapshot_job (
	snapshot_id VARCHAR(160) NOT NULL,
	zone_name VARCHAR(253) NOT NULL,
	revision_id VARCHAR(160) NOT NULL,
	revision_digest VARCHAR(71) NOT NULL,
	revision_recorded_at TIMESTAMP WITH TIME ZONE NOT NULL,
	delegation_count BIGINT NOT NULL,
	state VARCHAR(32) DEFAULT 'RECEIVING' NOT NULL,
	last_index INTEGER DEFAULT '-1' NOT NULL,
	final_index INTEGER,
	apply_index INTEGER DEFAULT '0' NOT NULL,
	cleanup_cursor VARCHAR(253) DEFAULT '' NOT NULL,
	PRIMARY KEY (snapshot_id)
);

CREATE TABLE zone_snapshot_chunk (
	snapshot_id VARCHAR(160) NOT NULL,
	batch_index INTEGER NOT NULL,
	payload_digest VARCHAR(71) NOT NULL,
	payload BYTEA NOT NULL,
	PRIMARY KEY (snapshot_id, batch_index)
);

CREATE TABLE zone_revision_clock (
	revision_id VARCHAR(160) NOT NULL,
	recorded_at TIMESTAMP WITH TIME ZONE NOT NULL,
	PRIMARY KEY (revision_id)
);

CREATE TABLE zone_deferred_delta (
	inbox_id VARCHAR(71) NOT NULL,
	zone_name VARCHAR(253) NOT NULL,
	recorded_at TIMESTAMP WITH TIME ZONE NOT NULL,
	batch_index INTEGER NOT NULL,
	PRIMARY KEY (inbox_id)
);

CREATE TABLE operator_read_snapshot (
	projection_key VARCHAR(255) NOT NULL,
	value JSONB,
	progress JSONB DEFAULT '{}' NOT NULL,
	PRIMARY KEY (projection_key)
);

CREATE TABLE operator_read_cache (
	projection_key VARCHAR(255) NOT NULL,
	source_id VARCHAR(160) NOT NULL,
	value JSONB NOT NULL,
	PRIMARY KEY (projection_key, source_id)
);

CREATE TABLE inbox_event (
	inbox_id VARCHAR(71) NOT NULL,
	event_id VARCHAR(160) NOT NULL,
	event_source VARCHAR(512) NOT NULL,
	event_digest VARCHAR(71) NOT NULL,
	payload BYTEA NOT NULL,
	kafka_topic VARCHAR(255) NOT NULL,
	kafka_partition INTEGER NOT NULL,
	kafka_offset BIGINT NOT NULL,
	accepted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (inbox_id),
	CONSTRAINT uq_inbox_source_event UNIQUE (event_source, event_id)
);

CREATE UNIQUE INDEX uq_inbox_coordinate ON inbox_event (kafka_topic, kafka_partition, kafka_offset) WHERE kafka_partition >= 0;

CREATE TABLE quarantined_event (
	kafka_topic VARCHAR(255) NOT NULL,
	kafka_partition INTEGER NOT NULL,
	kafka_offset BIGINT NOT NULL,
	payload_digest VARCHAR(71) NOT NULL,
	error_code VARCHAR(128) NOT NULL,
	recorded_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (kafka_topic, kafka_partition, kafka_offset)
);

CREATE TABLE zone_revision_progress (
	zone_name VARCHAR(253) NOT NULL,
	revision_id VARCHAR(160) NOT NULL,
	revision_digest VARCHAR(71) NOT NULL,
	previous_revision_id VARCHAR(160),
	previous_revision_digest VARCHAR(71),
	last_batch_index INTEGER NOT NULL,
	final_batch_seen BOOLEAN DEFAULT 'false' NOT NULL,
	received_batches INTEGER DEFAULT '0' NOT NULL,
	received_changes BIGINT DEFAULT '0' NOT NULL,
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (zone_name, revision_id)
);

CREATE TABLE domain_delegation (
	domain_name VARCHAR(253) NOT NULL,
	zone_name VARCHAR(253) NOT NULL,
	active BOOLEAN NOT NULL,
	nameservers TEXT[] NOT NULL,
	first_revision_id VARCHAR(160) NOT NULL,
	last_revision_id VARCHAR(160) NOT NULL,
	last_operation VARCHAR(32) NOT NULL,
	generation INTEGER DEFAULT '1' NOT NULL,
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (domain_name)
);

CREATE INDEX ix_domain_delegation_zone_active ON domain_delegation (zone_name, active);

CREATE TABLE domain_delegation_lifecycle (
	domain_name VARCHAR(253) NOT NULL,
	zone_name VARCHAR(253) NOT NULL,
	delegation_generation BIGINT NOT NULL,
	state VARCHAR(16) NOT NULL,
	zone_revision_id VARCHAR(160) NOT NULL,
	event_id VARCHAR(160) NOT NULL,
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (domain_name)
);

CREATE TABLE crawler_zone_domain_stat (
	zone_name VARCHAR(253) NOT NULL,
	total_delegations BIGINT DEFAULT '0' NOT NULL,
	active_delegations BIGINT DEFAULT '0' NOT NULL,
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (zone_name)
);

CREATE TABLE frontier_item (
	frontier_id VARCHAR(160) NOT NULL,
	url TEXT NOT NULL,
	domain_name VARCHAR(253) NOT NULL,
	state VARCHAR(32) NOT NULL,
	priority INTEGER DEFAULT '100' NOT NULL,
	attempt_count INTEGER DEFAULT '0' NOT NULL,
	next_attempt_at TIMESTAMP WITH TIME ZONE,
	worker_id VARCHAR(255),
	lease_expires_at TIMESTAMP WITH TIME ZONE,
	last_reason_code VARCHAR(128),
	triage_policy_version VARCHAR(128),
	triage_reason_codes TEXT[] DEFAULT '{}' NOT NULL,
	triage_url TEXT,
	triage_protocol VARCHAR(16),
	triage_content_type VARCHAR(255),
	triage_content_bytes INTEGER DEFAULT '0' NOT NULL,
	triage_content_digest VARCHAR(71),
	triage_latest_content_date VARCHAR(32),
	triage_observed_at TIMESTAMP WITH TIME ZONE,
	depth INTEGER DEFAULT '0' NOT NULL,
	snapshot_id VARCHAR(160),
	links_found INTEGER DEFAULT '0' NOT NULL,
	first_seen_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (frontier_id),
	UNIQUE (url)
);

CREATE INDEX ix_frontier_incoming_age ON frontier_item (first_seen_at, (frontier_id COLLATE "C")) WHERE triage_observed_at IS NULL AND state IN ('DISCOVERED', 'RETRY_SCHEDULED', 'RUNNING', 'RECHECK');

CREATE INDEX ix_frontier_rejected_recent ON frontier_item (triage_observed_at DESC, frontier_id COLLATE "C" DESC) WHERE state = 'SKIP' AND triage_observed_at IS NOT NULL;

CREATE INDEX ix_frontier_domain_claim ON frontier_item (domain_name, priority DESC, frontier_id);

CREATE INDEX ix_frontier_state_listing ON frontier_item (state, priority DESC, first_seen_at, url);

CREATE INDEX ix_frontier_technical_recheck ON frontier_item (state, (frontier_id COLLATE "C")) INCLUDE (next_attempt_at, last_reason_code, domain_name) WHERE state='EXHAUSTED' OR (state='RECHECK' AND last_reason_code='TECHNICAL_RECHECK_DEFERRED');

CREATE INDEX ix_frontier_listing ON frontier_item (priority DESC, first_seen_at, url);

CREATE INDEX ix_frontier_claim ON frontier_item (state, next_attempt_at, priority);

CREATE INDEX ix_frontier_zone_listing ON frontier_item (reverse(split_part(reverse(domain_name), '.', 1)), priority DESC, first_seen_at, url);

CREATE INDEX ix_frontier_revisit_claim ON frontier_item (priority DESC, frontier_id) WHERE state IN ('RETRY_SCHEDULED', 'SKIP', 'RECHECK', 'EXPANDED', 'RUNNING');

CREATE INDEX ix_frontier_discovered_claim ON frontier_item (priority DESC, frontier_id) WHERE state = 'DISCOVERED';

CREATE TABLE crawler_object_count_delta (
	backend_pid INTEGER NOT NULL,
	metric VARCHAR(64) NOT NULL,
	item_delta BIGINT NOT NULL,
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (backend_pid, metric)
);

CREATE TABLE crawler_frontier_state_stat (
	state VARCHAR(32) NOT NULL,
	item_count BIGINT DEFAULT '0' NOT NULL,
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (state)
);

CREATE TABLE crawler_frontier_state_delta (
	backend_pid INTEGER NOT NULL,
	state VARCHAR(32) NOT NULL,
	item_delta BIGINT NOT NULL,
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (backend_pid, state)
);

CREATE TABLE crawler_triaged_domain (
	frontier_id VARCHAR(160) NOT NULL,
	first_completed_at TIMESTAMP WITH TIME ZONE NOT NULL,
	last_completed_at TIMESTAMP WITH TIME ZONE NOT NULL,
	PRIMARY KEY (frontier_id)
);

CREATE INDEX ix_crawler_triaged_domain_first_completed ON crawler_triaged_domain (first_completed_at);

CREATE TABLE crawler_triage_completion_stat (
	stat_key VARCHAR(32) NOT NULL,
	completed_domains BIGINT DEFAULT '0' NOT NULL,
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (stat_key)
);

CREATE TABLE exploration_policy (
	policy_id VARCHAR(128) NOT NULL,
	version INTEGER NOT NULL,
	state VARCHAR(32) NOT NULL,
	definition JSONB NOT NULL,
	definition_digest VARCHAR(71) NOT NULL,
	pms_policy_ref VARCHAR(71),
	created_by VARCHAR(255) NOT NULL,
	activated_by VARCHAR(255),
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	validated_at TIMESTAMP WITH TIME ZONE,
	activated_at TIMESTAMP WITH TIME ZONE,
	PRIMARY KEY (policy_id, version),
	CONSTRAINT uq_exploration_policy_digest UNIQUE (definition_digest),
	UNIQUE (pms_policy_ref)
);

CREATE UNIQUE INDEX uq_exploration_policy_active ON exploration_policy (state) WHERE state = 'ACTIVE';

CREATE TABLE policy_projection_inbox (
	event_source VARCHAR(512) NOT NULL,
	event_id VARCHAR(160) NOT NULL,
	payload_digest VARCHAR(71) NOT NULL,
	payload BYTEA NOT NULL,
	topic VARCHAR(255) NOT NULL,
	kafka_partition INTEGER NOT NULL,
	kafka_offset BIGINT NOT NULL,
	received_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (event_source, event_id),
	CONSTRAINT uq_policy_projection_coordinate UNIQUE (topic, kafka_partition, kafka_offset)
);

CREATE TABLE policy_snapshot_projection (
	policy_ref VARCHAR(71) NOT NULL,
	content_schema VARCHAR(500) NOT NULL,
	source_language VARCHAR(35) NOT NULL,
	definition JSONB NOT NULL,
	line_paths JSONB NOT NULL,
	lines JSONB NOT NULL,
	publication_id VARCHAR(160) NOT NULL,
	activated_at TIMESTAMP WITH TIME ZONE NOT NULL,
	state VARCHAR(24) NOT NULL,
	event_digest VARCHAR(71) NOT NULL,
	PRIMARY KEY (policy_ref),
	CONSTRAINT ck_policy_snapshot_state CHECK (state IN ('ACTIVE','RETIRED'))
);

CREATE UNIQUE INDEX uq_policy_snapshot_active ON policy_snapshot_projection (state) WHERE state = 'ACTIVE';

CREATE TABLE crawler_linked_domain (
	domain_name VARCHAR(253) NOT NULL,
	zone_name VARCHAR(253) NOT NULL,
	authoritative_active BOOLEAN NOT NULL,
	first_observed_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (domain_name)
);

CREATE INDEX ix_crawler_linked_domain_zone_authoritative ON crawler_linked_domain (zone_name, authoritative_active);

CREATE TABLE frontier_worker (
	worker_id VARCHAR(255) NOT NULL,
	heartbeat_at TIMESTAMP WITH TIME ZONE NOT NULL,
	current_frontier_id VARCHAR(160),
	draining BOOLEAN DEFAULT 'false' NOT NULL,
	PRIMARY KEY (worker_id)
);

CREATE TABLE outbox_event (
	event_id VARCHAR(160) NOT NULL,
	event_type VARCHAR(255) NOT NULL,
	topic VARCHAR(255) NOT NULL,
	partition_key VARCHAR(255) NOT NULL,
	payload_digest VARCHAR(71) NOT NULL,
	payload BYTEA NOT NULL,
	state VARCHAR(16) DEFAULT 'PENDING' NOT NULL,
	attempt_count INTEGER DEFAULT '0' NOT NULL,
	last_error_code VARCHAR(128),
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	published_at TIMESTAMP WITH TIME ZONE,
	PRIMARY KEY (event_id)
);

CREATE INDEX ix_outbox_pending ON outbox_event (state, created_at);

CREATE TABLE delta_batch (
	delta_batch_id VARCHAR(200) NOT NULL,
	inbox_id VARCHAR(71) NOT NULL,
	zone_name VARCHAR(253) NOT NULL,
	revision_id VARCHAR(160) NOT NULL,
	revision_digest VARCHAR(71) NOT NULL,
	batch_index INTEGER NOT NULL,
	is_last_batch BOOLEAN NOT NULL,
	change_count INTEGER NOT NULL,
	applied_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (delta_batch_id),
	CONSTRAINT uq_delta_revision_batch UNIQUE (zone_name, revision_id, batch_index),
	FOREIGN KEY(inbox_id) REFERENCES inbox_event (inbox_id)
);

CREATE TABLE crawler_technical_recheck_schedule (
	frontier_id VARCHAR(160) COLLATE "C" NOT NULL,
	domain_name VARCHAR(253) NOT NULL,
	next_attempt_at TIMESTAMP WITH TIME ZONE,
	PRIMARY KEY (frontier_id),
	FOREIGN KEY(frontier_id) REFERENCES frontier_item (frontier_id)
);

CREATE TABLE frontier_provenance (
	provenance_id VARCHAR(160) NOT NULL,
	frontier_id VARCHAR(160) NOT NULL,
	origin_kind VARCHAR(32) NOT NULL,
	evidence_ref VARCHAR(200) NOT NULL,
	parent_url TEXT,
	active BOOLEAN DEFAULT 'true' NOT NULL,
	recorded_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (provenance_id),
	CONSTRAINT uq_frontier_provenance UNIQUE (frontier_id, origin_kind, evidence_ref),
	FOREIGN KEY(frontier_id) REFERENCES frontier_item (frontier_id)
);

CREATE TABLE frontier_triage_result (
	frontier_id VARCHAR(160) NOT NULL,
	policy_version VARCHAR(128) NOT NULL,
	observed_at TIMESTAMP WITH TIME ZONE NOT NULL,
	state VARCHAR(32) NOT NULL,
	reason_codes TEXT[] NOT NULL,
	resolved_url TEXT NOT NULL,
	protocol VARCHAR(16) NOT NULL,
	content_type VARCHAR(255) NOT NULL,
	content_bytes INTEGER NOT NULL,
	content_digest VARCHAR(71) NOT NULL,
	latest_content_date VARCHAR(32),
	PRIMARY KEY (frontier_id, policy_version, observed_at),
	FOREIGN KEY(frontier_id) REFERENCES frontier_item (frontier_id)
);

CREATE INDEX ix_frontier_triage_progress ON frontier_triage_result (frontier_id, policy_version, observed_at) INCLUDE (state, content_digest);

CREATE INDEX ix_frontier_triage_observed ON frontier_triage_result (observed_at);

CREATE TABLE frontier_redirect_observation (
	frontier_id VARCHAR(160) NOT NULL,
	observed_at TIMESTAMP WITH TIME ZONE NOT NULL,
	hop_index INTEGER NOT NULL,
	source_url TEXT NOT NULL,
	target_url TEXT NOT NULL,
	mechanism VARCHAR(32) NOT NULL,
	status_code INTEGER,
	PRIMARY KEY (frontier_id, observed_at, hop_index),
	FOREIGN KEY(frontier_id) REFERENCES frontier_item (frontier_id)
);

CREATE INDEX ix_frontier_redirect_observed ON frontier_redirect_observation (observed_at);

CREATE TABLE policy_localization_projection (
	policy_ref VARCHAR(71) NOT NULL,
	target_language VARCHAR(35) NOT NULL,
	state VARCHAR(24) NOT NULL,
	line_paths JSONB NOT NULL,
	lines JSONB NOT NULL,
	localization_ref VARCHAR(71) NOT NULL,
	error_code VARCHAR(128) NOT NULL,
	event_digest VARCHAR(71) NOT NULL,
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (policy_ref, target_language),
	CONSTRAINT ck_policy_localization_projection CHECK (state IN ('READY','FAILED')),
	FOREIGN KEY(policy_ref) REFERENCES policy_snapshot_projection (policy_ref)
);

CREATE TABLE exploration_policy_application (
	application_id VARCHAR(160) NOT NULL,
	policy_id VARCHAR(128) NOT NULL,
	version INTEGER NOT NULL,
	state VARCHAR(32) NOT NULL,
	last_frontier_id VARCHAR(160),
	processed_count BIGINT DEFAULT '0' NOT NULL,
	changed_count BIGINT DEFAULT '0' NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	completed_at TIMESTAMP WITH TIME ZONE,
	PRIMARY KEY (application_id),
	FOREIGN KEY(policy_id, version) REFERENCES exploration_policy (policy_id, version)
);

CREATE TABLE frontier_feature_set (
	feature_set_id VARCHAR(160) NOT NULL,
	frontier_id VARCHAR(160) NOT NULL,
	extractor_version VARCHAR(128) NOT NULL,
	content_digest VARCHAR(71) NOT NULL,
	resolved_url TEXT NOT NULL,
	features JSONB NOT NULL,
	observed_at TIMESTAMP WITH TIME ZONE NOT NULL,
	stored_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (feature_set_id),
	CONSTRAINT uq_frontier_feature_observation UNIQUE (frontier_id, extractor_version, content_digest, observed_at),
	FOREIGN KEY(frontier_id) REFERENCES frontier_item (frontier_id)
);

CREATE INDEX ix_frontier_feature_filter_stage ON frontier_feature_set ((features ->> 'filter_stage'));

CREATE INDEX ix_frontier_feature_observed ON frontier_feature_set (observed_at);

CREATE INDEX ix_frontier_feature_progress ON frontier_feature_set (frontier_id, observed_at) INCLUDE (feature_set_id, content_digest);

CREATE TABLE localized_subject_profile (
	policy_id VARCHAR(128) NOT NULL,
	version INTEGER NOT NULL,
	language VARCHAR(35) NOT NULL,
	state VARCHAR(32) NOT NULL,
	source_profile_ref VARCHAR(71) NOT NULL,
	translator_ref VARCHAR(256),
	localized_profile JSONB,
	localization_ref VARCHAR(71),
	request_payload JSONB,
	response_payload JSONB,
	error_code VARCHAR(128),
	attempt_count INTEGER DEFAULT '0' NOT NULL,
	next_attempt_at TIMESTAMP WITH TIME ZONE NOT NULL,
	worker_id VARCHAR(255),
	lease_expires_at TIMESTAMP WITH TIME ZONE,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (policy_id, version, language),
	FOREIGN KEY(policy_id, version) REFERENCES exploration_policy (policy_id, version),
	CONSTRAINT ck_localized_subject_profile_state CHECK (state IN ('PENDING', 'RUNNING', 'READY', 'RETRY_SCHEDULED', 'FAILED'))
);

CREATE INDEX ix_localized_subject_profile_queue ON localized_subject_profile (state, next_attempt_at);

CREATE TABLE document_snapshot (
	snapshot_id VARCHAR(160) NOT NULL,
	frontier_id VARCHAR(160) NOT NULL,
	source_url TEXT NOT NULL,
	resolved_url TEXT NOT NULL,
	content_type VARCHAR(255) NOT NULL,
	content_encoding VARCHAR(32) NOT NULL,
	content_bytes INTEGER NOT NULL,
	stored_bytes INTEGER NOT NULL,
	content_digest VARCHAR(71) NOT NULL,
	payload BYTEA NOT NULL,
	observed_at TIMESTAMP WITH TIME ZONE NOT NULL,
	stored_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (snapshot_id),
	CONSTRAINT uq_snapshot_frontier_digest UNIQUE (frontier_id, content_digest),
	FOREIGN KEY(frontier_id) REFERENCES frontier_item (frontier_id)
);

CREATE TABLE frontier_operator_command (
	command_id VARCHAR(160) NOT NULL,
	actor_id VARCHAR(255) NOT NULL,
	idempotency_key VARCHAR(200) NOT NULL,
	request_digest VARCHAR(71) NOT NULL,
	request_payload JSONB NOT NULL,
	frontier_id VARCHAR(160) NOT NULL,
	command_type VARCHAR(32) NOT NULL,
	reason_code VARCHAR(64) NOT NULL,
	rationale TEXT NOT NULL,
	scheduled_for TIMESTAMP WITH TIME ZONE NOT NULL,
	previous_state VARCHAR(32) NOT NULL,
	previous_next_attempt_at TIMESTAMP WITH TIME ZONE,
	recorded_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (command_id),
	CONSTRAINT uq_frontier_operator_command_idempotency UNIQUE (actor_id, idempotency_key),
	CONSTRAINT ck_frontier_operator_command_type CHECK (command_type = 'RESCHEDULE'),
	CONSTRAINT ck_frontier_operator_command_reason CHECK (reason_code IN ('OPERATOR_RECHECK', 'POLICY_CHANGED', 'INCIDENT_RECOVERY', 'TECHNICAL_RECOVERY')),
	FOREIGN KEY(frontier_id) REFERENCES frontier_item (frontier_id)
);

CREATE TABLE frontier_section (
	section_id VARCHAR(160) NOT NULL,
	frontier_id VARCHAR(160) NOT NULL,
	section_url TEXT NOT NULL,
	path_group TEXT NOT NULL,
	state VARCHAR(64) NOT NULL,
	workflow_state VARCHAR(64) DEFAULT 'IGNORED' NOT NULL,
	attempt_count INTEGER DEFAULT '0' NOT NULL,
	next_attempt_at TIMESTAMP WITH TIME ZONE,
	worker_id VARCHAR(160),
	lease_expires_at TIMESTAMP WITH TIME ZONE,
	last_reason_code VARCHAR(160),
	last_explored_at TIMESTAMP WITH TIME ZONE,
	last_snapshot_id VARCHAR(160),
	last_feature_set_id VARCHAR(160) NOT NULL,
	first_observed_at TIMESTAMP WITH TIME ZONE NOT NULL,
	last_observed_at TIMESTAMP WITH TIME ZONE NOT NULL,
	PRIMARY KEY (section_id),
	CONSTRAINT uq_frontier_section_url UNIQUE (frontier_id, section_url),
	FOREIGN KEY(frontier_id) REFERENCES frontier_item (frontier_id),
	FOREIGN KEY(last_snapshot_id) REFERENCES document_snapshot (snapshot_id),
	FOREIGN KEY(last_feature_set_id) REFERENCES frontier_feature_set (feature_set_id)
);

CREATE INDEX ix_frontier_section_workflow ON frontier_section (workflow_state, next_attempt_at, last_observed_at);

CREATE INDEX ix_frontier_section_state ON frontier_section (state, last_observed_at);

CREATE TABLE frontier_policy_decision (
	decision_id VARCHAR(160) NOT NULL,
	feature_set_id VARCHAR(160) NOT NULL,
	policy_id VARCHAR(128) NOT NULL,
	version INTEGER NOT NULL,
	state VARCHAR(32) NOT NULL,
	reason_codes TEXT[] NOT NULL,
	semantic_evidence JSONB DEFAULT '{}' NOT NULL,
	evaluated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (decision_id),
	FOREIGN KEY(policy_id, version) REFERENCES exploration_policy (policy_id, version),
	CONSTRAINT uq_feature_exploration_policy_decision UNIQUE (feature_set_id, policy_id, version),
	FOREIGN KEY(feature_set_id) REFERENCES frontier_feature_set (feature_set_id)
);

CREATE INDEX ix_frontier_policy_progress ON frontier_policy_decision (feature_set_id, policy_id, version) INCLUDE (decision_id, evaluated_at);

CREATE TABLE observed_host (
	observed_host_id VARCHAR(160) NOT NULL,
	feature_set_id VARCHAR(160) NOT NULL,
	source_frontier_id VARCHAR(160) NOT NULL,
	source_url TEXT NOT NULL,
	target_url TEXT NOT NULL,
	target_domain_name VARCHAR(253) NOT NULL,
	target_frontier_id VARCHAR(160) NOT NULL,
	anchor_text VARCHAR(500) NOT NULL,
	recorded_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (observed_host_id),
	CONSTRAINT uq_feature_target_host UNIQUE (feature_set_id, target_domain_name),
	FOREIGN KEY(feature_set_id) REFERENCES frontier_feature_set (feature_set_id),
	FOREIGN KEY(source_frontier_id) REFERENCES frontier_item (frontier_id)
);

CREATE INDEX ix_observed_host_target_domain ON observed_host (target_domain_name);

CREATE TABLE observed_link (
	observed_link_id VARCHAR(160) NOT NULL,
	snapshot_id VARCHAR(160) NOT NULL,
	source_url TEXT NOT NULL,
	target_url TEXT NOT NULL,
	target_domain_name VARCHAR(253) NOT NULL,
	target_frontier_id VARCHAR(160) NOT NULL,
	recorded_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (observed_link_id),
	CONSTRAINT uq_snapshot_target_url UNIQUE (snapshot_id, target_url),
	FOREIGN KEY(snapshot_id) REFERENCES document_snapshot (snapshot_id)
);

CREATE INDEX ix_observed_link_target_domain ON observed_link (target_domain_name);

CREATE TABLE cascade_dispatch (
	job_id VARCHAR(160) NOT NULL,
	frontier_id VARCHAR(160) NOT NULL,
	decision_id VARCHAR(160) NOT NULL,
	stage VARCHAR(32) NOT NULL,
	protocol VARCHAR(32) DEFAULT 'FILTER_ONLY_V3' NOT NULL,
	generation INTEGER NOT NULL,
	state VARCHAR(32) DEFAULT 'PENDING' NOT NULL,
	context JSONB NOT NULL,
	result JSONB,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	completed_at TIMESTAMP WITH TIME ZONE,
	PRIMARY KEY (job_id),
	FOREIGN KEY(frontier_id) REFERENCES frontier_item (frontier_id),
	FOREIGN KEY(decision_id) REFERENCES frontier_policy_decision (decision_id)
);

CREATE INDEX ix_cascade_dispatch_decision_state ON cascade_dispatch (decision_id, state);

CREATE INDEX ix_cascade_dispatch_progress ON cascade_dispatch (decision_id, state) INCLUDE (frontier_id, stage, protocol);

CREATE TABLE frontier_section_assessment (
	assessment_id VARCHAR(160) NOT NULL,
	section_id VARCHAR(160) NOT NULL,
	feature_set_id VARCHAR(160) NOT NULL,
	section_url TEXT NOT NULL,
	path_group TEXT NOT NULL,
	state VARCHAR(64) NOT NULL,
	text_digest VARCHAR(71),
	languages TEXT[] DEFAULT '{}' NOT NULL,
	language_confidence_bps INTEGER,
	localization_status VARCHAR(64),
	localization_ref VARCHAR(160),
	literal_subject_matches TEXT[] DEFAULT '{}' NOT NULL,
	literal_excluded_matches TEXT[] DEFAULT '{}' NOT NULL,
	duplicate_of TEXT,
	error_code VARCHAR(128),
	observed_at TIMESTAMP WITH TIME ZONE NOT NULL,
	stored_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (assessment_id),
	CONSTRAINT uq_section_feature_assessment UNIQUE (section_id, feature_set_id),
	FOREIGN KEY(section_id) REFERENCES frontier_section (section_id),
	FOREIGN KEY(feature_set_id) REFERENCES frontier_feature_set (feature_set_id)
);

CREATE INDEX ix_frontier_section_assessment_observed ON frontier_section_assessment (section_id, observed_at);

CREATE OR REPLACE FUNCTION reject_delivery_archive_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
          RAISE EXCEPTION 'Immutable delivery evidence cannot be changed';
        END $$;

DROP TRIGGER IF EXISTS immutable_delivery_evidence ON delivery_archive;

CREATE TRIGGER immutable_delivery_evidence BEFORE UPDATE OR DELETE ON delivery_archive FOR EACH ROW EXECUTE FUNCTION reject_delivery_archive_mutation();

DROP TRIGGER IF EXISTS immutable_delivery_evidence ON delivery_ack_receipt;

CREATE TRIGGER immutable_delivery_evidence BEFORE UPDATE OR DELETE ON delivery_ack_receipt FOR EACH ROW EXECUTE FUNCTION reject_delivery_archive_mutation();

CREATE OR REPLACE FUNCTION discovery_receipt_delivery_id(value bytea)
        RETURNS text LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $$
            SELECT convert_from(value,'UTF8')::jsonb->'data'->>'delivery_id'
        $$;

CREATE INDEX IF NOT EXISTS ix_delivery_ack_original
        ON delivery_ack_receipt
        (discovery_receipt_delivery_id(payload));

CREATE INDEX IF NOT EXISTS ix_delivery_archive_receipt_cover ON delivery_archive(delivery_id) INCLUDE(stream_id);

CREATE INDEX IF NOT EXISTS ix_delivery_stream_receipt_cover ON delivery_stream(stream_id) INCLUDE(recipient,topic);

CREATE INDEX IF NOT EXISTS ix_delivery_incoming_receipt_cover ON delivery_received(delivery_id) INCLUDE(sender,committed_at);

CREATE OR REPLACE FUNCTION aelev_update_zone_domain_stat()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'INSERT' THEN
                INSERT INTO crawler_zone_domain_stat(
                    zone_name,total_delegations,active_delegations,updated_at)
                VALUES(NEW.zone_name,1,CASE WHEN NEW.active THEN 1 ELSE 0 END,now())
                ON CONFLICT(zone_name) DO UPDATE SET
                    total_delegations=crawler_zone_domain_stat.total_delegations+1,
                    active_delegations=crawler_zone_domain_stat.active_delegations
                        + CASE WHEN NEW.active THEN 1 ELSE 0 END,
                    updated_at=now();
            ELSIF TG_OP = 'DELETE' THEN
                UPDATE crawler_zone_domain_stat SET
                    total_delegations=total_delegations-1,
                    active_delegations=active_delegations
                        - CASE WHEN OLD.active THEN 1 ELSE 0 END,
                    updated_at=now() WHERE zone_name=OLD.zone_name;
            ELSIF OLD.zone_name IS DISTINCT FROM NEW.zone_name
                  OR OLD.active IS DISTINCT FROM NEW.active THEN
                UPDATE crawler_zone_domain_stat SET
                    total_delegations=total_delegations
                        - CASE WHEN OLD.zone_name<>NEW.zone_name THEN 1 ELSE 0 END,
                    active_delegations=active_delegations
                        - CASE WHEN OLD.active THEN 1 ELSE 0 END,
                    updated_at=now() WHERE zone_name=OLD.zone_name;
                INSERT INTO crawler_zone_domain_stat(
                    zone_name,total_delegations,active_delegations,updated_at)
                VALUES(
                    NEW.zone_name,
                    CASE WHEN OLD.zone_name<>NEW.zone_name THEN 1 ELSE 0 END,
                    CASE WHEN NEW.active THEN 1 ELSE 0 END,
                    now())
                ON CONFLICT(zone_name) DO UPDATE SET
                    total_delegations=crawler_zone_domain_stat.total_delegations
                        + CASE WHEN OLD.zone_name<>NEW.zone_name THEN 1 ELSE 0 END,
                    active_delegations=crawler_zone_domain_stat.active_delegations
                        + CASE WHEN NEW.active THEN 1 ELSE 0 END,
                    updated_at=now();
            END IF;
            IF TG_OP = 'DELETE' THEN
                UPDATE crawler_linked_domain SET authoritative_active=false
                WHERE domain_name=OLD.domain_name;
                RETURN OLD;
            END IF;
            UPDATE crawler_linked_domain SET authoritative_active=NEW.active
            WHERE domain_name=NEW.domain_name;
            RETURN NEW;
        END $$;

CREATE OR REPLACE FUNCTION aelev_update_frontier_state_stat()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP='UPDATE' AND OLD.state IS NOT DISTINCT FROM NEW.state THEN
                RETURN NEW;
            END IF;
            IF TG_OP IN ('UPDATE','DELETE') THEN
                INSERT INTO crawler_frontier_state_delta(
                    backend_pid,state,item_delta,updated_at)
                VALUES(pg_backend_pid(),OLD.state,-1,now())
                ON CONFLICT(backend_pid,state) DO UPDATE SET
                    item_delta=crawler_frontier_state_delta.item_delta-1,
                    updated_at=EXCLUDED.updated_at;
            END IF;
            IF TG_OP IN ('INSERT','UPDATE') THEN
                INSERT INTO crawler_frontier_state_delta(
                    backend_pid,state,item_delta,updated_at)
                VALUES(pg_backend_pid(),NEW.state,1,now())
                ON CONFLICT(backend_pid,state) DO UPDATE SET
                    item_delta=crawler_frontier_state_delta.item_delta+1,
                    updated_at=EXCLUDED.updated_at;
                RETURN NEW;
            END IF;
            RETURN OLD;
        END $$;

CREATE OR REPLACE FUNCTION aelev_compact_frontier_state_stat()
        RETURNS void LANGUAGE plpgsql AS $$
        BEGIN
            LOCK TABLE frontier_item IN SHARE ROW EXCLUSIVE MODE;
            INSERT INTO crawler_frontier_state_stat(state,item_count,updated_at)
            SELECT state,sum(item_delta)::bigint,now()
            FROM crawler_frontier_state_delta GROUP BY state
            ON CONFLICT(state) DO UPDATE SET
                item_count=crawler_frontier_state_stat.item_count
                    + EXCLUDED.item_count,
                updated_at=EXCLUDED.updated_at;
            DELETE FROM crawler_frontier_state_delta;
        END $$;

CREATE OR REPLACE FUNCTION aelev_record_linked_domain()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            INSERT INTO crawler_linked_domain(
                domain_name,zone_name,authoritative_active,first_observed_at)
            VALUES(
                NEW.target_domain_name,
                substring(NEW.target_domain_name from '[^.]+$'),
                EXISTS(SELECT 1 FROM domain_delegation
                    WHERE domain_name=NEW.target_domain_name AND active),
                NEW.recorded_at)
            ON CONFLICT(domain_name) DO NOTHING;
            RETURN NEW;
        END $$;

DROP TRIGGER IF EXISTS trg_aelev_zone_domain_stat ON domain_delegation;

CREATE TRIGGER trg_aelev_zone_domain_stat AFTER INSERT OR UPDATE OF zone_name,active OR DELETE ON domain_delegation FOR EACH ROW EXECUTE FUNCTION aelev_update_zone_domain_stat();

DROP TRIGGER IF EXISTS trg_aelev_frontier_state_stat ON frontier_item;

CREATE TRIGGER trg_aelev_frontier_state_stat AFTER INSERT OR UPDATE OF state OR DELETE ON frontier_item FOR EACH ROW EXECUTE FUNCTION aelev_update_frontier_state_stat();

DROP TRIGGER IF EXISTS trg_aelev_observed_host_linked_domain ON observed_host;

CREATE TRIGGER trg_aelev_observed_host_linked_domain AFTER INSERT ON observed_host FOR EACH ROW EXECUTE FUNCTION aelev_record_linked_domain();

DROP TRIGGER IF EXISTS trg_aelev_observed_link_linked_domain ON observed_link;

CREATE TRIGGER trg_aelev_observed_link_linked_domain AFTER INSERT ON observed_link FOR EACH ROW EXECUTE FUNCTION aelev_record_linked_domain();

CREATE OR REPLACE FUNCTION aelev_count_retained_object()
      RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN
        INSERT INTO crawler_object_count_delta(backend_pid,metric,item_delta)
        VALUES(pg_backend_pid(),TG_ARGV[0],CASE WHEN TG_OP='INSERT' THEN 1 ELSE -1 END)
        ON CONFLICT(backend_pid,metric) DO UPDATE SET
          item_delta=crawler_object_count_delta.item_delta+EXCLUDED.item_delta,
          updated_at=now();
        RETURN NULL;
      END $$;

CREATE TRIGGER aelev_count_inbox_event AFTER INSERT OR DELETE ON inbox_event
          FOR EACH ROW EXECUTE FUNCTION aelev_count_retained_object('accepted_events');

CREATE TRIGGER aelev_count_quarantined_event AFTER INSERT OR DELETE ON quarantined_event
          FOR EACH ROW EXECUTE FUNCTION aelev_count_retained_object('quarantined_events');

CREATE TRIGGER aelev_count_document_snapshot AFTER INSERT OR DELETE ON document_snapshot
          FOR EACH ROW EXECUTE FUNCTION aelev_count_retained_object('snapshots');

CREATE TRIGGER aelev_count_observed_link AFTER INSERT OR DELETE ON observed_link
          FOR EACH ROW EXECUTE FUNCTION aelev_count_retained_object('observed_links');

CREATE TRIGGER aelev_count_observed_host AFTER INSERT OR DELETE ON observed_host
          FOR EACH ROW EXECUTE FUNCTION aelev_count_retained_object('observed_hosts');

CREATE TRIGGER aelev_count_frontier_feature_set AFTER INSERT OR DELETE ON frontier_feature_set
          FOR EACH ROW EXECUTE FUNCTION aelev_count_retained_object('feature_sets');

CREATE OR REPLACE FUNCTION aelev_project_technical_recheck()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP='DELETE' THEN
                DELETE FROM crawler_technical_recheck_schedule
                WHERE frontier_id=OLD.frontier_id;
                RETURN OLD;
            END IF;
            IF NEW.state='RECHECK'
                AND NEW.last_reason_code='TECHNICAL_RECHECK_DEFERRED' THEN
                INSERT INTO crawler_technical_recheck_schedule
                    (frontier_id,domain_name,next_attempt_at)
                VALUES (NEW.frontier_id,NEW.domain_name,NEW.next_attempt_at)
                ON CONFLICT (frontier_id) DO UPDATE SET
                    domain_name=EXCLUDED.domain_name,
                    next_attempt_at=EXCLUDED.next_attempt_at;
            ELSE
                DELETE FROM crawler_technical_recheck_schedule
                WHERE frontier_id=NEW.frontier_id;
            END IF;
            RETURN NEW;
        END $$;

CREATE TRIGGER aelev_technical_recheck_projection
        AFTER INSERT OR DELETE OR UPDATE OF state,last_reason_code,
            next_attempt_at,domain_name ON frontier_item
        FOR EACH ROW EXECUTE FUNCTION aelev_project_technical_recheck();

LOCK TABLE domain_delegation,frontier_item,observed_host,observed_link IN SHARE ROW EXCLUSIVE MODE;

DELETE FROM crawler_zone_domain_stat;

INSERT INTO crawler_zone_domain_stat(
            zone_name,total_delegations,active_delegations)
        SELECT zone_name,count(*),count(*) FILTER(WHERE active)
        FROM domain_delegation GROUP BY zone_name;

DELETE FROM crawler_frontier_state_stat;

DELETE FROM crawler_frontier_state_delta;

INSERT INTO crawler_frontier_state_stat(state,item_count)
        SELECT state,count(*) FROM frontier_item GROUP BY state;

DELETE FROM crawler_linked_domain;

INSERT INTO crawler_linked_domain(
            domain_name,zone_name,authoritative_active,first_observed_at)
        SELECT linked.domain_name,
               substring(linked.domain_name from '[^.]+$'),
               EXISTS(SELECT 1 FROM domain_delegation d
                   WHERE d.domain_name=linked.domain_name AND d.active),
               linked.first_observed_at
        FROM (
            SELECT target_domain_name AS domain_name,min(recorded_at) first_observed_at
            FROM (
                SELECT target_domain_name,recorded_at FROM observed_host
                UNION ALL
                SELECT target_domain_name,recorded_at FROM observed_link
            ) observations GROUP BY target_domain_name
        ) linked;

LOCK TABLE inbox_event,quarantined_event,document_snapshot,observed_link,observed_host,frontier_feature_set IN SHARE ROW EXCLUSIVE MODE;

DELETE FROM crawler_object_count_delta;

INSERT INTO crawler_object_count_delta(backend_pid,metric,item_delta)
          SELECT pg_backend_pid(),'accepted_events',count(*) FROM inbox_event;

INSERT INTO crawler_object_count_delta(backend_pid,metric,item_delta)
          SELECT pg_backend_pid(),'quarantined_events',count(*) FROM quarantined_event;

INSERT INTO crawler_object_count_delta(backend_pid,metric,item_delta)
          SELECT pg_backend_pid(),'snapshots',count(*) FROM document_snapshot;

INSERT INTO crawler_object_count_delta(backend_pid,metric,item_delta)
          SELECT pg_backend_pid(),'observed_links',count(*) FROM observed_link;

INSERT INTO crawler_object_count_delta(backend_pid,metric,item_delta)
          SELECT pg_backend_pid(),'observed_hosts',count(*) FROM observed_host;

INSERT INTO crawler_object_count_delta(backend_pid,metric,item_delta)
          SELECT pg_backend_pid(),'feature_sets',count(*) FROM frontier_feature_set;

LOCK TABLE frontier_item IN SHARE ROW EXCLUSIVE MODE;

DELETE FROM crawler_technical_recheck_schedule;

INSERT INTO crawler_technical_recheck_schedule
            (frontier_id,domain_name,next_attempt_at)
        SELECT frontier_id,domain_name,next_attempt_at FROM frontier_item
        WHERE state='RECHECK'
            AND last_reason_code='TECHNICAL_RECHECK_DEFERRED';
