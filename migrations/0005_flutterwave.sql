-- 0005_flutterwave.sql — the payment provider is now Flutterwave (Paystack before this).

-- The provider's transaction id is stored in one column. Rename the old Paystack column once.
do $$
begin
  if exists (select 1 from information_schema.columns where table_name = 'transactions' and column_name = 'paystack_id')
     and not exists (select 1 from information_schema.columns where table_name = 'transactions' and column_name = 'provider_id') then
    alter table transactions rename column paystack_id to provider_id;
  end if;
end $$;

-- Which provider took the payment. Existing rows were Paystack payments; refunds for them are
-- issued in the Paystack dashboard, because the Flutterwave refund API cannot reach them.
alter table transactions add column if not exists provider text not null default 'paystack';

-- Customer-facing fee note: replace the seeded Paystack wording only if the owner has not edited it.
update store_settings
   set data = jsonb_set(data, '{paystackFeeInfoNote}',
         '"This fee is charged by Flutterwave, our payment provider, to process your payment."'::jsonb)
 where id = 1
   and data->>'paystackFeeInfoNote' = 'This fee is charged by Paystack, our payment provider, to process your payment.';
