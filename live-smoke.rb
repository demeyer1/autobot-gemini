require 'json'
require 'tmpdir'
require 'timeout'

module LiveSmoke
  SERVER = 'autobot-gemini'
  TOOL = "mcp_#{SERVER}_list_apps"
  PROMPT = "Run a read-only connection test. Call #{TOOL} exactly once with empty arguments. " \
           "Use only that tool, with no screenshots, shell or subagents. Read the total number of apps " \
           "from the result, including installed apps that are not running. Reply only with SMOKE_OK " \
           "and the total as an integer, separated by a space. If the call fails, reply SMOKE_FAILED."

  def self.count(output)
    if output.is_a?(String)
      text = output.lines.map(&:strip)
      rows = text.select { |s| s.start_with?('✅ Found ') }
      if rows.size == 1 && (m = rows.first.match(/\A✅ Found (\d+) app\(s\): (\d+) running, (\d+) installed-not-running\.\z/))
        total, running, other = m.captures.map(&:to_i)
        raise 'The tool output is incomplete.' unless total == running + other &&
          text.count { |line| line.match?(/\A- .+ \(pid \d+\)/) } == running
        return total
      end
      return count(JSON.parse(output))
    end
    if output.is_a?(Hash)
      raise 'The tool reported an error.' if output['isError'] || output['error'] || output['truncated'] || output['success'] == false
      return count(output.fetch('structuredContent')) if output.key?('structuredContent')
      return count(output.fetch('content')) if output.key?('content')
      return count(output.fetch('apps')) if output.key?('apps')
    elsif output.is_a?(Array)
      if output.length == 1 && output.first.is_a?(Hash) && output.first['type'] == 'text'
        return count(output.first.fetch('text'))
      end
      return output.length if output.all? { |a| a.is_a?(Hash) && a['name'].is_a?(String) && a['pid'].is_a?(Integer) }
    end
    raise 'Unrecognized Cua app-list result.'
  end

  def self.validate(raw)
    events = raw.each_line.reject { |s| s.strip.empty? }.map { |s| JSON.parse(s) }
    first, last = events.first, events.last
    id = first && first['conversation_id']
    raise 'Missing conversation boundaries.' unless id.is_a?(String) && !id.empty? &&
      first['event'] == 'init' && last['event'] == 'result'
    steps = events[1...-1].map do |event|
      step = event['step_update']
      raise 'Unexpected conversation activity.' unless event['event'] == 'step_update' && step &&
        step['conversation_id'] == id && !step['subagent_info']
      step
    end.select { |step| step['step_type'] == 'tool' }
    done = steps.select { |s| s['state'] == 'DONE' }
    raise 'Expected one completed Cua call.' unless done.size == 1 &&
      steps.map { |s| s['step_index'] }.uniq == [done.first['step_index']] && done.first['step_index'].is_a?(Integer)
    steps.each do |step|
      info = step['tool_info'] || {}
      direct = step['tool_name'] == TOOL && [TOOL, 'list_apps'].include?(info['name']) && [nil, {}].include?(info['parameters'])
      lazy = step['tool_name'] == 'call_mcp_tool' && info['name'] == 'call_mcp_tool' &&
             info['parameters'] == {'ServerName' => SERVER, 'ToolName' => 'list_apps', 'Arguments' => {}}
      raise 'An unexpected tool was called.' unless (direct || lazy) && !info['error']
    end
    n = count(done.first.fetch('tool_info').fetch('output'))
    result = last['result'] || {}
    raise 'Gemini did not return the verified tool result.' unless result['conversation_id'] == id &&
      result['status'] == 'SUCCESS' && !result['error'] && result['response'].to_s.strip == "SMOKE_OK #{n}"
    true
  rescue JSON::ParserError, KeyError, TypeError
    raise 'The CLI returned an unrecognized stream.'
  end

  def self.run(env, cli)
    Dir.mktmpdir('autobot-gemini-live-') do |dir|
      path = File.join(dir, 'events')
      File.open(path, 'wb', 0600) do |out|
        pid = Process.spawn(env, *cli, '--output-format', 'stream-json', '--print-timeout', '175s',
                            '-p', PROMPT, in: File::NULL, out: out, err: File::NULL, chdir: dir, pgroup: true)
        begin
          _, status = Timeout.timeout(185) { Process.wait2(pid) }
        rescue Timeout::Error, Interrupt
          begin
            Process.kill('KILL', -pid)
          rescue Errno::ESRCH
            # The CLI exited as its deadline expired.
          end
          Process.wait(pid)
          raise 'The live check was interrupted or timed out.'
        end
        raise 'Gemini CLI failed. Check personal sign-in, model access and subscription quota.' unless status.success?
      end
      validate(File.read(path, encoding: 'UTF-8'))
    end
    puts 'Live test passed. Gemini called the local Cua tool and returned its actual app count.'
  end
end
