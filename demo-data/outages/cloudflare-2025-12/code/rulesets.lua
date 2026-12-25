-- Evaluates rulesets for each request. The `results` block below is the snippet
-- from Cloudflare's report; the rest is a minimal evaluator written around it.
local M = {}

function M.evaluate(rules, killed)
  local ruleset_results, rule_results = {}, {}
  for _, rule in ipairs(rules) do
    local rule_result = { id = rule.id, action = rule.action }
    if not killed[rule.id] and rule.action == "execute" then
      ruleset_results[#ruleset_results + 1] = { matched = #rule.rules }
      rule_result.execute = { results_index = tostring(#ruleset_results) }
    end
    rule_results[#rule_results + 1] = rule_result
  end
  for _, rule_result in ipairs(rule_results) do
    if rule_result.action == "execute" and rule_result.execute then
      rule_result.execute.results = ruleset_results[tonumber(rule_result.execute.results_index)]
    end
  end
  return rule_results
end

return M
