INSERT INTO stand_incident_type (code, title, default_level) VALUES
  ('remark', 'Замечание / краткий таймаут', 'L1'),
  ('minor_repeat', 'Повторные сбои второстепенного сервиса', 'L2'),
  ('outage', 'Недоступность основного сервиса', 'L3'),
  ('multi_down', 'Падение нескольких ключевых сервисов', 'L4');

INSERT INTO stand_service (code, title) VALUES
  ('auth', 'Сервис аутентификации'),
  ('portal', 'Основной портал'),
  ('backup', 'Резервное копирование');

INSERT INTO stand_rule_params (id, n, t_minutes, t1_minutes, t2_minutes, webhook_enabled, target_url)
VALUES (1, 3, 60, 5, 15, TRUE, 'http://registry.internal/intake');

UPDATE stand_incident_type t
SET default_level_id = l.id
FROM stand_level l
WHERE t.default_level = l.code AND t.default_level_id IS NULL;
