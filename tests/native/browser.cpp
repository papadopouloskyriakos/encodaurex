#include "profile_config.hpp"
#include <arpa/inet.h>
#include <curl/curl.h>

using namespace ea::safety;
namespace fs = std::filesystem;
namespace {
class Driver {
  std::string address, session;
  std::unique_ptr<Child> driver;
  static size_t receive(char *data, size_t size, size_t count, void *context) {
    auto &output = *static_cast<std::string *>(context);
    if (output.size() + size * count > 65536)
      return 0;
    output.append(data, size * count);
    return size * count;
  }

public:
  Json request(const std::string &verb, const std::string &path,
               const Json &body = nullptr) {
    std::unique_ptr<CURL, decltype(&curl_easy_cleanup)> curl(curl_easy_init(),
                                                             curl_easy_cleanup);
    check(bool(curl), "curl initialization failed");
    std::string url = address + path, response, payload = body.dump();
    std::unique_ptr<curl_slist, decltype(&curl_slist_free_all)> headers(
        curl_slist_append(nullptr,
                          "Content-Type: application/json; charset=utf-8"),
        curl_slist_free_all);
    curl_easy_setopt(curl.get(), CURLOPT_URL, url.c_str());
    curl_easy_setopt(curl.get(), CURLOPT_NOPROXY, "*");
    curl_easy_setopt(curl.get(), CURLOPT_CUSTOMREQUEST, verb.c_str());
    curl_easy_setopt(curl.get(), CURLOPT_TIMEOUT, 90L);
    curl_easy_setopt(curl.get(), CURLOPT_CONNECTTIMEOUT, 2L);
    curl_easy_setopt(curl.get(), CURLOPT_HTTPHEADER, headers.get());
    if (!body.is_null())
      curl_easy_setopt(curl.get(), CURLOPT_POSTFIELDS, payload.c_str());
    curl_easy_setopt(curl.get(), CURLOPT_WRITEFUNCTION, receive);
    curl_easy_setopt(curl.get(), CURLOPT_WRITEDATA, &response);
    check(curl_easy_perform(curl.get()) == CURLE_OK,
          "local WebDriver unavailable");
    auto result = Json::parse(response).at("value");
    if (result.contains("error"))
      throw std::runtime_error("WebDriver " +
                               result.at("error").get<std::string>() + " on " +
                               path.substr(path.find_last_of('/') + 1));
    return result;
  }
  Driver(const Path &binary, const Path &browser, const Path &dir) {
    Fd socket_fd(socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0));
    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    socklen_t size = sizeof(addr);
    check(
        socket_fd.value >= 0 &&
            !bind(socket_fd.value, reinterpret_cast<sockaddr *>(&addr), size) &&
            !getsockname(socket_fd.value, reinterpret_cast<sockaddr *>(&addr),
                         &size),
        "cannot reserve local port");
    int port = ntohs(addr.sin_port);
    socket_fd.reset();
    address = "http://127.0.0.1:" + std::to_string(port);
    Fd log(open((dir / "webdriver.log").c_str(),
                O_CREAT | O_EXCL | O_WRONLY | O_CLOEXEC, 0600));
    driver = std::make_unique<Child>(
        std::vector<std::string>{binary, "--port=" + std::to_string(port)},
        log.value, -1, log.value);
    bool ready = false;
    for (int retry = 0; retry < 100 && !ready; ++retry) {
      check(driver->poll() < 0, "WebDriver exited");
      try {
        ready = request("GET", "/status").at("ready") == true;
      } catch (const std::exception &) {
      }
      if (!ready)
        std::this_thread::sleep_for(50ms);
    }
    check(ready, "WebDriver not ready");
    Json chrome = {
        {"binary", browser.string()},
        {"args",
         {"--headless=new", "--remote-debugging-pipe",
          "--disable-dev-shm-usage", "--window-size=1366,768", "--no-first-run",
          "--disable-background-networking"}},
        {"prefs",
         {{"download.default_directory", (dir / "downloads").string()},
          {"download.prompt_for_download", false},
          {"profile.default_content_setting_values.automatic_downloads", 1}}}};
    auto result = request(
        "POST", "/session",
        {{"capabilities",
          {{"alwaysMatch",
            {{"browserName", "chrome"}, {"goog:chromeOptions", chrome}}}}}});
    session = "/session/" + result.at("sessionId").get<std::string>();
  }
  ~Driver() {
    try {
      if (!session.empty())
        request("DELETE", session);
    } catch (...) {
    }
  }
  Json call(std::string method, std::string path, Json body = nullptr) {
    return request(method, session + path, body);
  }
  Json script(std::string code, Json args = Json::array(), bool async = false) {
    return call("POST", async ? "/execute/async" : "/execute/sync",
                {{"script", code}, {"args", args}});
  }
  std::string element(const std::string &selector) {
    return call("POST", "/element",
                {{"using", "css selector"}, {"value", selector}})
        .at("element-6066-11e4-a52e-4f735466cecf")
        .get<std::string>();
  }
  void click(const std::string &selector) {
    try {
      call("POST", "/element/" + element(selector) + "/click", Json::object());
    } catch (const std::exception &error) {
      auto context = script(
          "const target=document.querySelector(arguments[0]); "
          "return "
          "{view:document.querySelector('[aria-current=page]')?.dataset.view, "
          "mode:document.querySelector('#mode')?.value, "
          "dialog:document.querySelector('dialog[open]')?.id, "
          "visible:!!target?.getClientRects().length, "
          "disabled:target?.disabled}",
          {selector});
      throw std::runtime_error(selector + ": " + error.what() + " " +
                               context.dump());
    }
  }
  void type(const std::string &selector, const std::string &text) {
    call("POST", "/element/" + element(selector) + "/value", {{"text", text}});
  }
  void select(const std::string &selector, const std::string &value) {
    click(selector + " option[value='" + value + "']");
  }
  void wait(std::string expression, int seconds = 35) {
    auto end = Clock::now() + std::chrono::seconds(seconds);
    while (script("return Boolean(" + expression + ")") != true) {
      check(Clock::now() < end, "browser timed out waiting for " + expression);
      std::this_thread::sleep_for(100ms);
    }
  }
  Json state() {
    return script("const done=arguments[arguments.length-1]; "
                  "fetch('/api/state',{headers:{Authorization:'Bearer "
                  "'+sessionStorage.getItem('ea-owner')}}).then(r=>r.json())."
                  "then(done).catch(()=>done(null))",
                  Json::array(), true);
  }
};
void append32(std::string &text, unsigned value) {
  for (int index = 0; index < 4; ++index)
    text.push_back(static_cast<char>(value >> (8 * index)));
}
std::string waveform() {
  std::string raw = "WAVEJUNK";
  append32(raw, 5);
  raw.append("trial\0", 6);
  raw += "fmt ";
  append32(raw, 16);
  raw.append("\x01\0\x02\0", 4);
  append32(raw, 48000);
  append32(raw, 384000);
  raw.append("\x08\0\x20\0", 4);
  raw += "data";
  append32(raw, 25 * 48000 * 8);
  std::string frame;
  append32(frame, 4321);
  append32(frame, static_cast<unsigned>(-7654));
  raw.reserve(raw.size() + 25 * 48000 * 8);
  for (int sample = 0; sample < 25 * 48000; ++sample)
    raw += frame;
  std::string out = "RIFF";
  append32(out, raw.size());
  return out + raw;
}
Path download(Driver &web, const Path &dir, const std::string &button) {
  std::set<Path> before;
  for (const auto &entry : fs::directory_iterator(dir))
    before.insert(entry.path());
  web.click(button);
  auto until = Clock::now() + 60s;
  while (Clock::now() < until) {
    for (const auto &entry : fs::directory_iterator(dir)) {
      auto path = entry.path();
      if (!before.contains(path) &&
          !path.filename().string().starts_with('.') &&
          path.extension() != ".crdownload" && fs::is_regular_file(path))
        return path;
    }
    std::this_thread::sleep_for(100ms);
  }
  throw std::runtime_error("browser download missing");
}
void import(Driver &web, const Path &wav) {
  web.click("[data-view=trial]");
  web.select("#mode", "import");
  web.type("#file", wav);
  web.click("#run");
}
void full_gate(Driver &web, const Path &dir) {
  auto downloads = dir / "downloads";
  auto viewport = [&](int width, int height) {
    web.call("POST", "/goog/cdp/execute",
             {{"cmd", "Emulation.setDeviceMetricsOverride"},
              {"params",
               {{"width", width},
                {"height", height},
                {"deviceScaleFactor", 1},
                {"mobile", false}}}});
  };
  auto fits = [&] {
    check(web.script(
              "return document.documentElement.scrollHeight<=innerHeight && "
              "document.documentElement.scrollWidth<=innerWidth") == true,
          "control room overflows viewport");
  };
  for (auto width : {1366, 390}) {
    viewport(width, width == 390 ? 844 : 768);
    for (auto view : {"trial", "player", "results", "journal"}) {
      web.click(std::string("[data-view=") + view + "]");
      fits();
    }
  }
  viewport(1366, 768);
  auto option = [&](const std::string &selector, const std::string &value) {
    web.script(
        "let "
        "select=document.querySelector(arguments[0]);select.value=arguments[1];"
        "select.dispatchEvent(new Event('change',{bubbles:true}))",
        {selector, value});
  };
  option("#journalFilter", "Simulation");
  web.type("#runNote", "Native gate reference");
  web.call("POST", "/refresh", Json::object());
  web.wait(
      "document.querySelector('#linkstate').textContent==='Owner connected' && "
      "document.querySelector('#verdict').textContent==='Clean pass'");
  web.click("[data-view=journal]");
  web.wait(
      "document.querySelector('#runNote').value==='Native gate reference'");
  auto receipt =
      Json::parse(contents(download(web, downloads, "#journalExport")));
  check(receipt.at("source") == "Simulation" &&
            receipt.at("note") == "Native gate reference" &&
            receipt.at("report").at("recovered_bytes") == 4097,
        "journal receipt differs after reload");
  option("#journalFilter", "Imported WAV");
  web.click("#compareOpen");
  option("#baseline", receipt.at("id"));
  web.wait("document.querySelector('#compare').innerText.includes('4097')");
  web.script("document.querySelector('#compare').close()");
  option("#journalFilter", "Tape · operator selected");
  web.wait("!document.querySelector('#journalEmpty').hidden");
  web.click("[data-view=trial]");
  web.select("#mode", "cable");
  web.click("#guideOpen");
  web.wait(
      "document.querySelector('#guideRoute').textContent.includes('HAT "
      "line-in') && document.querySelectorAll('#guideList li').length===3");
  web.script("document.querySelector('#guideRoute').closest('dialog').close()");
  if (web.state().at("hardware") == true) {
    web.click("[data-view=trial]");
    web.wait("document.querySelector('#mode').value==='cable' && "
             "!document.querySelector('#run').disabled");
    web.click("#run");
    web.wait("document.querySelector('#arm').open");
    web.click("#arm button[value=cancel]");
  } else
    check(web.script("return document.querySelector('#run').disabled") == true,
          "hardware control enabled on software host");
  check(web.state().at("source") == "Simulation",
        "arm dialog or hardware selection started a job");
  web.select("#mode", "simulate");
  check(web.state().value("music_available", false),
        "full gate requires installed CPU models");
  web.click("[data-view=player]");
  auto save = [&](const std::string &name) {
    web.select("#musicAsset", name);
    return download(web, downloads, "#saveMusic");
  };
  auto run = [&](const std::string &asset) {
    web.click("#musicRun");
    web.wait("!document.querySelector('#musicResults').hidden && "
             "Array.from(document.querySelector('#musicAsset').options).some("
             "opt=>opt.value==='" +
                 asset + "')",
             90);
  };
  Path side_a;
  for (auto bitrate : {"3", "6"}) {
    web.select("#musicMode", "master");
    web.click("#useDemo");
    web.select("#musicRate", bitrate);
    auto stereo = web.script(
        "const "
        "done=arguments[arguments.length-1];document.querySelector('#"
        "musicInput').files[0].arrayBuffer().then(buffer=>{let data=new "
        "DataView(buffer),peaks=[0,0],leak=false;for(let i=0;i<48000;i++){let "
        "left=data.getInt16(44+i*4,true),right=data.getInt16(46+i*4,true);if(i<"
        "24000){leak ||= right!==0;peaks[0]=Math.max(peaks[0],left)}else{leak "
        "||= "
        "left!==0;peaks[1]=Math.max(peaks[1],right)}}done(buffer.byteLength==="
        "192044&&!leak&&peaks.every(p=>p>0))}).catch(()=>done(false))",
        Json::array(), true);
    check(stereo == true, "stereo test sample changed");
    run("clean.ecdc");
    auto clean = save("clean.ecdc"), decoded = save("clean-codec.wav");
    side_a = save("side-a.wav");
    auto side_b = save("side-b.wav");
    web.call("POST", "/refresh", Json::object());
    web.click("[data-view=player]");
    web.wait("!document.querySelector('#musicResults').hidden");
    web.select("#musicMode", "sides");
    web.type("#musicInput", side_b.string() + "\n" + side_a.string());
    run("recovered.ecdc");
    check(file_hash(clean) == file_hash(save("recovered.ecdc")) &&
              file_hash(decoded) == file_hash(save("reconstructed.wav")),
          "reverse-side recovery differs");
    check(Json::parse(contents(save("report.json"))).at("buffer").at("mode") ==
              "offline playback model, no audio device",
          "file recovery mislabeled");
    web.select("#musicMode", "listen");
    web.type("#musicInput", clean);
    run("reconstructed.wav");
    web.click("#monitorMusic");
    web.wait("!document.querySelector('#audio').hidden && "
             "document.querySelector('#audio').ended",
             20);
  }
  auto duplicate = dir / "duplicate.wav";
  fs::copy_file(side_a, duplicate);
  web.select("#musicMode", "sides");
  web.type("#musicInput", side_a.string() + "\n" + duplicate.string());
  web.click("#musicRun");
  web.wait("document.querySelector('#status').textContent.includes('Music job "
           "failed') && document.querySelector('#musicResults').hidden",
           90);
  web.click("[data-view=trial]");
  web.select("#mode", "simulate");
  web.click("#run");
  web.wait("!document.querySelector('#results').hidden && "
           "document.querySelector('#verdict').textContent==='Clean pass'");
  web.click("#lock");
  web.wait("document.querySelector('#access').open && "
           "sessionStorage.getItem('ea-owner')===null && "
           "sessionStorage.getItem('ea-journal')===null");
}
void sign_in(Driver &web, const std::string &url, const Path &key) {
  web.call("POST", "/url", {{"url", url}});
  check(web.script(
            "const u=new URL(arguments[0]); return location.origin===u.origin "
            "&& (u.protocol==='https:' || (u.protocol==='http:' && "
            "['localhost','127.0.0.1'].includes(u.hostname)))",
            {url}) == true,
        "untrusted or redirected sign-in origin");
  web.type("#key", trim(contents(key, 128)));
  web.click("#unlock button");
  web.wait("!document.querySelector('#access').open");
}
void c60_gate(Driver &web, const Path &dir) {
  auto previous = web.state();
  web.click("[data-view=trial]");
  web.click("#archiveOpen");
  web.wait("!document.querySelector('#archiveStatus').textContent.includes('"
           "Loading')");
  web.click("#takeArchive summary");
  web.click("#prepareTake");
  web.wait("document.querySelector('#archiveStatus').textContent.includes('No "
           "signal sent')");
  auto stimulus = download(web, dir / "downloads", "#saveStimulus");
  web.type("#takeUpload", stimulus);
  web.click("#importTake");
  web.wait("document.querySelector('#archiveStatus').textContent.includes('"
           "Clean pass')");
  auto capture = download(web, dir / "downloads", "#captureFile");
  check(file_hash(capture) == file_hash(stimulus), "archived WAV changed");
  auto report =
      Json::parse(contents(download(web, dir / "downloads", "#reportFile")));
  check(report.at("exact_bytes") == true &&
            report.at("source") == "Imported WAV",
        "incorrect archived evidence");
  web.click("#recheck");
  web.wait("document.querySelector('#archiveReport').options.length===2 && "
           "!document.querySelector('#recheck').disabled");
  web.click("#prepareTake");
  web.wait("!document.querySelector('#prepareTake').disabled && "
           "document.querySelector('#archiveStatus').textContent.includes('No "
           "signal sent')");
  web.click("#importTake");
  web.wait("document.querySelector('#archiveStatus').textContent.includes('"
           "does not match the selected take')");
  check(web.state() == previous, "archive gate replaced the operator result");
}
void saved_capture(Driver &web, const Path &dir, const Path &expected) {
  const auto before = web.state();
  check((before.at("phase") == "complete" || before.at("phase") == "failed") &&
            before.contains("capture_id") && before.contains("report"),
        "no completed capture and analyzer report to verify");
  web.click("[data-view=results]");
  web.wait("!document.querySelector('#saveCapture').hidden && "
           "!document.querySelector('#saveCapture').disabled");
  const auto audio = download(web, dir / "downloads", "#saveCapture");
  const auto report = download(web, dir / "downloads", "#export");
  check(file_hash(audio) == file_hash(expected) &&
            audio.stem() == report.stem() &&
            Json::parse(contents(report)) == before.at("report"),
        "downloaded WAV or report differs from the expected capture");
  const auto after = web.state();
  check(after.at("sequence") == before.at("sequence") &&
            after.at("capture_id") == before.at("capture_id"),
        "active capture changed while verifying downloads");
}
void gate(Driver &web, const Path &dir) {
  auto initial = web.state();
  check((initial.at("phase") == "ready" ||
         (initial.at("phase") == "complete" &&
          initial.at("source") == "Simulation")) &&
            !initial.value("replay_available", false) &&
            !initial.contains("music_files") && !initial.contains("capture_id"),
        "refusing to replace an operator's live job or capture");
  auto original = waveform();
  auto input = dir / "source.wav", downloads = dir / "downloads";
  store(input, original);
  import(web, input);
  auto failed =
      "!document.querySelector('#results').hidden && "
      "document.querySelector('#verdict').textContent==='Trial did not pass'";
  web.wait(failed);
  auto first = web.state().at("capture_id").get<std::string>();
  auto path = "/api/capture/" + first + ".wav";
  auto range = web.script(
      "const done=arguments[arguments.length-1],p=arguments[0];(async()=>{let "
      "a=await fetch(p),b=await fetch(p,{headers:{Authorization:'Bearer "
      "'+sessionStorage.getItem('ea-owner'),Range:'bytes=90000-210099'}});done("
      "[a.status,b.status,(await "
      "b.arrayBuffer()).byteLength,b.headers.get('cache-control'),b.headers."
      "get('content-type')]);})().catch(()=>done(null))",
      {path}, true);
  check(range.is_array() && range[0] == 401 && range[1] == 206 &&
            range[2] == 120100 &&
            range[3].get<std::string>().find("no-store") != std::string::npos &&
            range[4] == "audio/wav",
        "range or authorization gate failed");
  web.call("POST", "/refresh", Json::object());
  web.wait(failed);
  web.call("POST", "/goog/cdp/execute",
           {{"cmd", "Emulation.setDeviceMetricsOverride"},
            {"params",
             {{"width", 390},
              {"height", 844},
              {"deviceScaleFactor", 1},
              {"mobile", false}}}});
  check(web.script("return document.documentElement.scrollHeight<=innerHeight "
                   "&& document.documentElement.scrollWidth<=innerWidth") ==
            true,
        "phone layout overflow");
  auto saved = download(web, downloads, "#saveCapture"),
       report = download(web, downloads, "#export");
  check(contents(saved, 11 * 1024 * 1024) == original &&
            saved.stem() == report.stem(),
        "capture bytes or report filename differ");
  auto verdict = Json::parse(contents(report));
  check(verdict.at("verdict") == "fail" &&
            verdict.at("source") == "Imported WAV",
        "failed import mislabeled");
  import(web, saved);
  web.wait(failed);
  check(web.state().at("capture_id").get<std::string>() != first &&
            Json::parse(contents(download(web, downloads, "#export"))) ==
                verdict,
        "reanalyzed result differs");
  check(web.script(
            "const "
            "done=arguments[arguments.length-1];fetch(arguments[0],{headers:{"
            "Authorization:'Bearer "
            "'+sessionStorage.getItem('ea-owner')}}).then(r=>done(r.status))",
            {path}, true) == 404,
        "expired capture still accessible");
  web.click("[data-view=trial]");
  web.select("#mode", "simulate");
  web.click("[data-view=player]");
  web.select("#musicMode", "reference");
  auto clean = download(web, downloads, "#downloadWav");
  import(web, clean);
  auto passed = "!document.querySelector('#results').hidden && "
                "document.querySelector('#verdict').textContent==='Clean pass'";
  web.wait(passed);
  check(file_hash(clean) == file_hash(download(web, downloads, "#saveCapture")),
        "clean WAV changed");
  store(input, std::string(90, 'x'));
  import(web, input);
  web.wait("document.querySelector('#status').textContent.includes('invalid or "
           "unsupported capture')");
  check(!web.state().contains("capture_id"), "invalid capture published");
  web.select("#mode", "simulate");
  web.click("#run");
  web.wait(passed);
  check(web.state().at("source") == "Simulation" &&
            !web.state().contains("capture_id"),
        "incorrect simulation evidence");
}
} // namespace
int main(int argc, char **argv) {
  try {
    bool full = argc == 6 && std::string(argv[5]) == "--full";
    bool saved = argc == 7 && std::string(argv[5]) == "--saved-capture";
    bool c60 = argc == 6 && std::string(argv[5]) == "--c60";
    check(argc == 5 || full || saved || c60,
          "usage: encodaurex-browser-gate DRIVER CHROME URL "
          "PRIVATE_KEY [--full | --c60 | --saved-capture EXPECTED_WAV]");
    umask(0077);
    char pattern[] = "/tmp/ea-webdriver-XXXXXX";
    check(mkdtemp(pattern), "cannot create browser workspace");
    Path dir = pattern;
    struct Cleanup {
      Path root;
      ~Cleanup() {
        std::error_code error;
        fs::remove_all(root, error);
      }
    } cleanup{dir};
    fs::create_directory(dir / "downloads");
    Driver driver(fs::canonical(argv[1]), fs::canonical(argv[2]), dir);
    sign_in(driver, argv[3], argv[4]);
    if (c60) {
      c60_gate(driver, dir);
      std::cout << "C60 browser archive, exact download, reanalysis and wrong "
                   "take checks passed. No hardware activated.\n";
      return 0;
    }
    if (saved) {
      saved_capture(driver, dir, fs::canonical(argv[6]));
      std::cout << "Browser downloaded the matching WAV and report without "
                   "replacing the active capture.\n";
      return 0;
    }
    gate(driver, dir);
    if (full) {
      full_gate(driver, dir);
      std::cout
          << "Native Chromium control room and both music rates passed.\n";
    }
    std::cout << "Native Chromium capture and reimport gate passed. No "
                 "hardware activated.\n";
    return 0;
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
