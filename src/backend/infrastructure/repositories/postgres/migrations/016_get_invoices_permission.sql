-- 016: get_invoices tool permission — admin only (the tool had no row, so the assistant never saw it).

INSERT INTO tool_permissions (tool_name, environment, allowed_roles) VALUES
    ('get_invoices', '*', ARRAY['admin'])
ON CONFLICT DO NOTHING;
