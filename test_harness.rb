# Offline regression checks. All writable paths are in a temporary directory.
require_relative 'harness'

def fails(message)
  begin
    yield
  rescue RuntimeError => err
    raise unless err.message.include?(message)
    return
  end
  raise "Expected failure containing #{message.inspect}"
end

Dir.mktmpdir('autobot-gemini-test-') do |tmp|
  h = Harness.new(File.join(tmp, 'Example User & Co'))
  data = {'driver' => File.join(h.home, 'Applications/CuaDriver.app/Contents/MacOS/cua-driver'),
          'cli' => '/example/agy', 'trusted' => false}
  other = {'command' => 'another-tool'}
  h.atomic(h.mcp, JSON.generate('custom' => true, 'mcpServers' => {'other' => other}))
  h.configure_mcp(data, nil)
  first = File.binread(h.mcp)
  h.configure_mcp(data, data)
  raise 'Reinstall changed existing config' unless File.binread(h.mcp) == first
  config = h.mcp_snapshot.first
  raise 'Existing configuration lost' unless config['custom'] && config['mcpServers']['other'] == other
  raise 'Incorrect socket' unless config['mcpServers'][Harness::SERVER]['args'] == ['mcp', '--socket', h.socket]
  config['mcpServers'][Harness::SERVER] = other
  h.atomic(h.mcp, JSON.generate(config))
  fails('existing, different') { h.configure_mcp(data, data) }
  fails('settings changed') { h.atomic(h.mcp, first, expected: 'old contents') }
  h.atomic(h.mcp, '{')
  fails('Invalid JSON') { h.configure_mcp(data, nil) }
  raise 'Invalid config overwritten' unless File.read(h.mcp) == '{'
  raise 'Trusted flag in standard mode' if h.cli_command(data).include?('--dangerously-skip-permissions')
  trusted = data.merge('trusted' => true)
  raise 'Missing trusted profile' unless h.cli_command(trusted).include?('--dangerously-skip-permissions') &&
    h.service_xml(trusted).include?('<string>unrestricted</string>')
  raise 'Unsafe XML path' unless h.service_xml(trusted).include?('Example User &amp; Co')
  raise 'Credit setting missing' unless JSON.parse(h.cli_command(trusted).last)['useG1Credits'] == false
  raise 'Key passed to child' unless h.clean_env.key?('GEMINI_API_KEY') && h.clean_env['GEMINI_API_KEY'].nil?
  h.atomic(File.join(h.home, '.gemini/antigravity-cli/settings.json'), JSON.generate('modelProvider' => 'custom'))
  fails('custom provider') { h.cli_command(trusted) }
end

id = 'synthetic-session'
output = "✅ Found 3 app(s): 1 running, 2 installed-not-running.\n- Example (pid 42)"
step = {'conversation_id' => id, 'step_type' => 'tool', 'step_index' => 1, 'state' => 'DONE',
        'tool_name' => LiveSmoke::TOOL, 'tool_info' => {'name' => LiveSmoke::TOOL, 'output' => output}}
events = [{'event' => 'init', 'conversation_id' => id},
          {'event' => 'step_update', 'step_update' => step},
          {'event' => 'result', 'result' => {'conversation_id' => id, 'status' => 'SUCCESS', 'response' => 'SMOKE_OK 3'}}]
stream = -> { events.map { |event| JSON.generate(event) }.join("\n") }
raise unless LiveSmoke.validate(stream.call)
events.last['result']['response'] = 'SMOKE_OK 4'
fails('verified tool result') { LiveSmoke.validate(stream.call) }
step['tool_name'] = 'other_tool'
fails('unexpected tool') { LiveSmoke.validate(stream.call) }
events.delete_at(1)
fails('completed Cua call') { LiveSmoke.validate(stream.call) }
puts 'Offline configuration, profile, preservation and live-result checks passed.'
