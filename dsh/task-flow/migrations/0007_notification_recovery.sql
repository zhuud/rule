alter table tb_tf_outbox drop constraint chk_tf_outbox_status;
alter table tb_tf_outbox add constraint chk_tf_outbox_status check (status in ('pending', 'sent', 'failed', 'skipped', 'unknown'));

-- The old worker wrote its first attempt after sending, so even a pending row with zero attempts could have been sent.
update tb_tf_outbox set status = 'unknown', last_error = 'legacy-receipt-unverified', updated_at = now()
where status in ('pending', 'failed');
