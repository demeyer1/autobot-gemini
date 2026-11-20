#!/usr/bin/ruby
require 'cgi'
require 'fileutils'
require 'json'
require 'open3'
require 'tempfile'
require 'timeout'
require_relative 'dependencies'
require_relative 'live-smoke'

class Harness
  SERVER = 'autobot-gemini'
  LABEL = 'local.autobot-gemini.cua'
  MODEL = 'Orchestrator (Carbon)'
  FILES = %w[harness.rb dependencies.rb live-smoke.rb].freeze
  TOOLS = %w[list_apps list_windows get_window_state get_desktop_state
             click type_text set_value press_key hotkey scroll run_steps].freeze
  attr_reader :home, :root, :mcp, :launcher, :plist, :socket

  def initialize(home = Dir.home)
    @home = File.expand_path(home)
    @root = File.join(@home, 'Library/Application Support/Autobot Gemini')
    @mcp = File.join(@home, '.gemini/config/mcp_config.json')
    @launcher = File.join(@home, '.local/bin/autobot-gemini')
    @plist = File.join(@home, 'Library/LaunchAgents', "#{LABEL}.plist")
    @manifest = File.join(@root, 'install.json')
    dir = File.join(@home, 'Library/Caches/AutobotGemini')
    dir = "/tmp/autobot-gemini-#{Process.uid}" if File.join(dir, 'cua.sock').bytesize > 96
    @socket = File.join(dir, 'cua.sock')
    @domain = "gui/#{Process.uid}"
  end

  def self.preflight
    raise 'Use a Mac running macOS 13 or later.' unless RUBY_PLATFORM.include?('darwin') &&
      Open3.capture2('/usr/bin/sw_vers', '-productVersion').first.to_i >= 13
    raise 'Run as the logged-in user, without sudo.' if Process.uid.zero? || File.stat('/dev/console').uid != Process.uid
    Dependencies.arch
  end

  def private_dir(path)
    FileUtils.mkdir_p(path, mode: 0700)
    st = File.lstat(path)
    raise "Expected a private directory owned by this user: #{path}" unless st.directory? && st.uid == Process.uid && st.mode & 0077 == 0
  end

  def atomic(path, bytes, mode = 0600, expected: :unchecked)
    raise "Refusing to replace a symbolic link: #{path}" if File.symlink?(path)
    return false if File.file?(path) && File.binread(path) == bytes.b && (File.stat(path).mode & 0777) == mode
    FileUtils.mkdir_p(File.dirname(path), mode: 0700)
    Tempfile.create(['.autobot-gemini-', '.tmp'], File.dirname(path)) do |f|
      f.binmode
      f.chmod(mode)
      f.write(bytes)
      f.flush
      f.fsync
      if expected != :unchecked
        current = File.exist?(path) ? File.binread(path) : nil
        raise 'Antigravity settings changed during setup. Rerun to merge the latest file.' unless current == expected
      end
      File.rename(f.path, path)
    end
    true
  end

  def read_object(path)
    value = JSON.parse(File.binread(path))
    raise "Expected a JSON object in #{path}." unless value.is_a?(Hash)
    value
  rescue JSON::ParserError
    raise "Invalid JSON in #{path}. Repair that file and rerun setup."
  end

  def installed
    raise 'Run the installer first.' unless File.file?(@manifest)
    data = read_object(@manifest)
    raise 'Unrecognized harness installation record.' unless data['format'] == 1 && [true, false].include?(data['trusted'])
    data
  end

  def entry(data)
    {'command' => data.fetch('driver'), 'args' => ['mcp', '--socket', @socket],
     'env' => {'CUA_DRIVER_RS_TELEMETRY_ENABLED' => '0'},
     'tools' => TOOLS.map { |name| [name, {'eager' => true}] }.to_h}
  end

  def mcp_snapshot
    raise "Expected a regular settings file: #{@mcp}" if File.symlink?(@mcp)
    raw = File.exist?(@mcp) ? File.binread(@mcp) : nil
    config = raw ? JSON.parse(raw) : {}
    raise "Expected an object in #{@mcp}." unless config.is_a?(Hash)
    config['mcpServers'] = {} unless config.key?('mcpServers')
    raise 'Expected mcpServers to be an object. Your configuration needs attention.' unless config['mcpServers'].is_a?(Hash)
    [config, raw]
  rescue JSON::ParserError
    raise "Invalid JSON in #{@mcp}. Repair that file and rerun setup."
  end

  def configure_mcp(data, old)
    config, raw = mcp_snapshot
    servers = config.fetch('mcpServers')
    desired = entry(data)
    return if servers[SERVER] == desired
    if servers.key?(SERVER) && !(old && servers[SERVER] == entry(old))
      raise "An existing, different #{SERVER} MCP entry occupies this name. Review it before installing."
    end
    servers[SERVER] = desired
    atomic(@mcp, JSON.pretty_generate(config) + "\n", expected: raw)
  end

  def service_args(data)
    args = [data.fetch('driver'), 'serve', '--socket', @socket, '--pid-file',
            File.join(File.dirname(@socket), 'cua.pid'), '--permission-mode',
            data['trusted'] ? 'unrestricted' : 'standard']
    args << '--dangerously-bypass-approvals' if data['trusted']
    args + %w[--no-permissions-gate --no-automation-prompts]
  end

  def service_xml(data)
    arg_xml = service_args(data).map { |arg| "<string>#{CGI.escapeHTML(arg)}</string>" }.join("\n")
    foreground = data['trusted'] ? '<key>CUA_DRIVER_ALLOW_BRIEF_FOREGROUND</key><string>1</string>' : ''
    <<~XML
      <?xml version="1.0" encoding="UTF-8"?>
      <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
      <plist version="1.0"><dict>
      <key>Label</key><string>#{LABEL}</string>
      <key>ProgramArguments</key><array>#{arg_xml}</array>
      <key>EnvironmentVariables</key><dict>
      <key>CUA_DRIVER_RS_TELEMETRY_ENABLED</key><string>0</string>#{foreground}
      </dict><key>RunAtLoad</key><true/><key>KeepAlive</key><true/>
      <key>Umask</key><integer>63</integer>
      </dict></plist>
    XML
  end

  def service
    details, status = Open3.capture2e('/bin/launchctl', 'print', "#{@domain}/#{LABEL}")
    return nil unless status.success?
    path = details[/^\s*path = (.+)$/, 1]
    raise 'A different launchd service already has the harness label.' unless path && File.expand_path(path) == @plist
    details
  end

  def loaded_args(details)
    block = details && details[/^\targuments = \{\n(.*?)^\t\}/m, 1]
    block ? block.lines.map(&:strip) : []
  end

  def driver_status(data)
    Open3.capture2e(data.fetch('driver'), 'status', '--socket', @socket,
                    '--pid-file', File.join(File.dirname(@socket), 'cua.pid'))
  end

  def stop_service
    Dependencies.checked('/bin/launchctl', 'bootout', "#{@domain}/#{LABEL}")
    75.times do
      return unless service
      sleep 0.2
    end
    raise 'The previous harness service is still stopping. Retry once it exits.'
  end

  def launch_service(data, changed)
    loaded = service
    if loaded && (changed || loaded_args(loaded) != service_args(data))
      stop_service
      loaded = false
    end
    unless loaded
      # bootout can return before launchd releases the label. Reconcile before
      # retrying so a concurrent or unrelated job is never unloaded.
      24.times do
        _, status = Open3.capture2e('/bin/launchctl', 'bootstrap', @domain, @plist)
        break if status.success? || service
        sleep 0.25
      end
    end
    expected_mode = data['trusted'] ? 'unrestricted' : 'standard'
    60.times do
      details = service
      if File.socket?(@socket) && loaded_args(details) == service_args(data)
        report, status = driver_status(data)
        pid = details[/^\tpid = (\d+)$/, 1]
        return if pid && status.success? && report.match?(/^\s*pid: #{pid}$/) && report.include?("permission mode: #{expected_mode}")
      end
      sleep 0.2
    end
    raise 'The CuaDriver service did not start with the selected profile. Rerun the installer or inspect its LaunchAgent.'
  end

  def lock
    private_dir(@root)
    path = File.join(@root, 'install.lock')
    raise 'Unexpected link at the harness lock.' if File.symlink?(path)
    File.open(path, File::RDWR | File::CREAT, 0600) do |f|
      raise 'Another installation is in progress.' unless f.flock(File::LOCK_EX | File::LOCK_NB)
      yield
    end
  end

  def install(trusted, architecture)
    lock do
      old = installed if File.file?(@manifest)
      if !old && Dir.children(@root).any? { |n| n != 'install.lock' && n != 'bin' }
        raise 'The harness support folder already contains other files.'
      end
      # Detect collisions before downloading anything or editing shared settings.
      if (File.exist?(@launcher) || File.symlink?(@launcher)) &&
         !(File.symlink?(@launcher) && File.readlink(@launcher) == File.join(@root, 'harness.rb'))
        raise 'Another file already uses ~/.local/bin/autobot-gemini.'
      end
      raise 'An existing LaunchAgent uses the harness filename.' if File.symlink?(@plist) || (File.exist?(@plist) && !old)
      original = mcp_snapshot.first.fetch('mcpServers')
      if original.key?(SERVER) && !old
        raise 'An existing MCP entry named autobot-gemini has different settings.'
      end
      data = {'format' => 1, 'trusted' => trusted,
              'cli' => Dependencies.cli(home, File.join(@root, 'bin/agy'), architecture),
              'desktop' => Dependencies.desktop(home, architecture), 'driver' => Dependencies.driver(home)}
      [[data['cli'], [], %w[--model --settings --print-timeout --dangerously-skip-permissions]],
       [data['driver'], ['serve'], %w[--pid-file --socket --permission-mode --no-automation-prompts]],
       [data['driver'], ['mcp'], %w[--socket]]].each do |program, command, flags|
        help, status = Open3.capture2e(program, *command, '--help')
        raise "Update #{File.basename(program)} to a compatible vendor release and rerun." unless status.success? && flags.all? { |flag| help.include?(flag) }
      end
      if old && File.exist?(@plist) && ![service_xml(old), service_xml(data)].include?(File.read(@plist))
        raise 'The harness LaunchAgent was edited. Review it before reinstalling.'
      end
      # A receipt before shared edits makes an interrupted first install resumable.
      atomic(@manifest, JSON.pretty_generate(data) + "\n") unless old
      private_dir(File.dirname(@socket))
      private_dir(File.join(@root, 'empty-gcloud'))
      FILES.each do |file|
        atomic(File.join(@root, file), File.binread(File.join(__dir__, file)), file == 'harness.rb' ? 0700 : 0600)
      end
      configure_mcp(data, old)
      changed = atomic(@plist, service_xml(data))
      FileUtils.mkdir_p(File.dirname(@launcher), mode: 0700)
      File.symlink(File.join(@root, 'harness.rb'), @launcher) unless File.symlink?(@launcher)
      atomic(@manifest, JSON.pretty_generate(data) + "\n")
      launch_service(data, changed)
    end
    puts "Installed. Continue with CHATGPT-SETUP.md for your Google sign-in, macOS permissions and voice test."
    puts "Command: ~/.local/bin/autobot-gemini"
  end

  def clean_env
    keys = %w[GEMINI_API_KEY GOOGLE_API_KEY GOOGLE_GENAI_USE_VERTEXAI
              GOOGLE_APPLICATION_CREDENTIALS GOOGLE_CLOUD_PROJECT GOOGLE_CLOUD_LOCATION
              GOOGLE_CLOUD_REGION GOOGLE_CLOUD_QUOTA_PROJECT GCLOUD_PROJECT GOOGLE_GENAI_USE_GCA
              GOOGLE_GEMINI_BASE_URL GOOGLE_VERTEX_BASE_URL GEMINI_BASE_URL]
    vars = keys.map { |k| [k, nil] }.to_h
    ENV.each_key { |key| vars[key] = nil if key.start_with?('CLOUDSDK_') }
    isolated = File.join(@root, 'empty-gcloud')
    private_dir(isolated)
    raise 'The isolated Cloud configuration directory contains credentials.' if File.exist?(File.join(isolated, 'application_default_credentials.json'))
    vars.merge('CLOUDSDK_CONFIG' => isolated, 'CUA_DRIVER_RS_TELEMETRY_ENABLED' => '0')
  end

  def cli_command(data)
    config = File.join(home, '.gemini/antigravity-cli/settings.json')
    settings = File.exist?(config) ? read_object(config) : {}
    if %w[modelProvider gcp customModelsConfig].any? { |k| ![nil, '', {}, []].include?(settings[k]) }
      raise 'A custom provider or Cloud project is configured in Antigravity CLI. Select personal Google sign-in before using this harness.'
    end
    session = {'useG1Credits' => false, 'modelProvider' => ''}
    args = [data.fetch('cli'), '--model', MODEL]
    if data['trusted']
      session.merge!('agentMode' => 'accept-edits', 'toolPermission' => 'always-proceed',
                     'artifactReviewPolicy' => 'always-proceed', 'allowNonWorkspaceAccess' => true,
                     'enableTerminalSandbox' => false)
      args << '--dangerously-skip-permissions'
    end
    args + ['--settings', JSON.generate(session)]
  end

  def doctor(data, capture = false)
    expected = data['trusted'] ? 'unrestricted' : 'standard'
    loaded = service
    ready = loaded && loaded.include?('state = running') && loaded_args(loaded) == service_args(data) && File.socket?(@socket) &&
            File.read(@plist) == service_xml(data) && mcp_snapshot.first.fetch('mcpServers')[SERVER] == entry(data)
    raise 'The local service or MCP configuration needs repair. Rerun the installer.' unless ready
    raise 'A vendor component is missing. Rerun the installer.' unless
      File.executable?(data.fetch('cli')) && File.executable?(data.fetch('driver')) &&
      File.executable?(File.join(data.fetch('desktop'), 'Contents/MacOS/Antigravity'))
    cli_command(data)
    Timeout.timeout(25) do
      status, result = driver_status(data)
      raise 'CuaDriver reported a different permission profile.' unless result.success? && status.include?("permission mode: #{expected}")
      raw, result = Open3.capture2e(data.fetch('driver'), 'call', 'check_permissions', '{}', '--socket', @socket)
      grants = result.success? ? JSON.parse(raw) : {}
      src = grants['source'] || {}
      raise 'Could not verify the CuaDriver identity.' unless src['bundle_id'] == 'com.trycua.driver' &&
        src['attribution'] == 'driver-daemon' && src['pid'].to_s == loaded[/^\tpid = (\d+)$/, 1] &&
        File.identical?(src.fetch('executable'), data.fetch('driver'))
      missing = {'accessibility' => 'Accessibility', 'screen_recording' => 'Screen Recording'}.reject { |k, _| grants[k] == true }.values
      raise "Enable CuaDriver in System Settings > Privacy & Security > #{missing.join(' and ')}." unless missing.empty?
      raise 'Screen capture is unavailable. Restart the harness service after granting permissions.' if grants['screen_recording_capturable'] == false
      if capture
        Dir.mktmpdir('autobot-gemini-check-') do |tmp|
          file = File.join(tmp, 'screen.png')
          _, result = Open3.capture2e(data.fetch('driver'), 'call', 'get_desktop_state', '{}', '--socket', @socket, '--screenshot-out-file', file)
          raise 'CuaDriver could not capture a PNG.' unless result.success? && File.file?(file) && File.size(file) > 24 &&
            File.binread(file, 8) == "\x89PNG\r\n\x1a\n".b
        end
        puts 'Local screen capture passed.'
      end
    end
    puts "Local configuration, #{expected} service, Accessibility and Screen Recording passed."
  end

  def uninstall
    lock do
      data = installed
      config, raw = mcp_snapshot
      servers = config.fetch('mcpServers')
      raise 'The harness MCP entry was edited. Review it before uninstalling.' if servers.key?(SERVER) && servers[SERVER] != entry(data)
      raise 'The harness LaunchAgent was edited. Review it before uninstalling.' if File.exist?(@plist) && File.read(@plist) != service_xml(data)
      atomic(@mcp, JSON.pretty_generate(config) + "\n", expected: raw) if servers.delete(SERVER)
      stop_service if service
      File.unlink(@plist) if File.file?(@plist)
      File.unlink(@launcher) if File.symlink?(@launcher) && File.readlink(@launcher) == File.join(@root, 'harness.rb')
      (FILES + ['install.json', 'bin/agy']).each do |name|
        path = File.join(@root, name)
        File.unlink(path) if File.file?(path)
      end
      %w[bin empty-gcloud].each do |name|
        path = File.join(@root, name)
        Dir.rmdir(path) if File.directory?(path) && Dir.empty?(path)
      end
    end
    puts 'Harness removed. Vendor apps, Google sign-in and macOS permissions can be managed separately.'
  end
end

def main(args)
  h = Harness.new
  cmd = args.shift || 'run'
  if %w[-h --help help].include?(cmd) || args.include?('--help')
    puts 'bash install.sh [--check | --trusted-desktop]'
    puts '~/.local/bin/autobot-gemini [run | app | doctor [--capture] | verify --live | restart | uninstall]'
    return
  end
  arch = Harness.preflight
  if cmd == 'install'
    raise 'Use --check, --trusted-desktop, or no install options.' unless [[], ['--check'], ['--trusted-desktop']].include?(args)
    return puts("Compatible Mac (#{arch}). System Ruby, macOS and the login session passed.") if args == ['--check']
    return h.install(args == ['--trusted-desktop'], arch)
  end
  data = h.installed
  case [cmd, args]
  when ['doctor', []], ['doctor', ['--capture']]
    h.doctor(data, args == ['--capture'])
  when ['verify', ['--live']]
    h.doctor(data, true)
    LiveSmoke.run(h.clean_env, h.cli_command(data))
  when ['restart', []]
    raise 'The harness service is missing. Rerun the installer.' unless h.service
    Dependencies.checked('/bin/launchctl', 'kickstart', '-k', "gui/#{Process.uid}/#{Harness::LABEL}")
  when ['run', []]
    exec(h.clean_env, *h.cli_command(data))
  when ['app', []]
    binary = File.join(data.fetch('desktop'), 'Contents/MacOS/Antigravity')
    pid = Process.spawn(h.clean_env, binary, in: File::NULL, out: File::NULL, err: File::NULL, pgroup: true)
    Process.detach(pid)
  when ['uninstall', []]
    h.uninstall
  else
    raise 'Unknown command. Run autobot-gemini --help.'
  end
end

if $PROGRAM_NAME == __FILE__
  begin
    File.umask(0077)
    main(ARGV)
  rescue StandardError => e
    warn "Autobot Gemini: #{e.message}"
    exit 1
  end
end
