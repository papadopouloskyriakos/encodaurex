#include "bench.hpp"
#include "fingerbot.hpp"
#include <iostream>

int main(int argc, char **argv) {
  using namespace ea;
  try {
    std::vector<std::string> args(argv + 1, argv + argc);
    if (args.size() == 4 && args[0] == "fingerbot" && args[1] == "dry-run") {
      std::cout << fingerbot(args[2], args[3]).dump() << '\n';
      return 0;
    }
    if (!args.empty() &&
        (args[0] == "cpu" || args[0] == "codec" || args[0] == "player")) {
      return guarded_music(args, [&]() {
        auto result = music_command(args);
        (args.size() > 1 && (args[1] == "stream" || args[1] == "live")
             ? std::cerr
             : std::cout)
            << result.dump() << '\n';
        return result.value("final_integrity", true) ? 0 : 1;
      });
    }
    if (!args.empty() &&
        (args[0] == "music" || args[0] == "simulate" || args[0] == "impair")) {
      std::cout << effects(args).dump() << '\n';
      return 0;
    }
    if (args.size() == 3 && args[0] == "console")
      return console(args[1], std::stoi(args[2]));
    if (args.size() == 3 && (args[0] == "io-play" || args[0] == "io-capture")) {
      bool replay = args[0] == "io-capture" && args[2] == "markers";
      audio_io(args[0] == "io-play", args[1], replay ? 32 : std::stoul(args[2]),
               replay);
      return 0;
    }
    if (args.empty() || args[0] == "--help") {
      std::cout
          << "EncodAurex native cassette bench\n  encode|decode "
             "[--format v1|v2] INPUT OUTPUT\n  demo|calibrate "
             "OUTPUT.wav\n  scan INPUT.wav\n  trial prepare OUTPUT.wav\n "
             " trial analyze INPUT.wav [--report REPORT.json]\n"
             "  console PRIVATE_KEY PORT\n  music OUTPUT.wav [--seconds "
             "SECONDS]\n"
             "  simulate|impair INPUT.wav OUTPUT.wav [OPTIONS]\n"
             "  codec inspect INPUT.ecdc\n  cpu decode INPUT.ecdc "
             "OUTPUT.wav --model DIRECTORY\n"
             "  cpu stream INPUT.ecdc --model DIRECTORY\n"
             "  player split INPUT.ecdc A.wav B.wav\n  player recover "
             "A.wav B.wav OUTPUT.ecdc\n"
             "  codec encode INPUT.wav OUTPUT.ecdc --model ENCODER "
             "[--bandwidth 3|6]\n"
             "  player record INPUT.wav NEW_DIR --encoder ENCODER "
             "--model DECODER\n"
             "  player replay SIDE.wav SIDE.wav NEW_DIR --model DECODER "
             "[--flip S --reserve S --capacity BYTES]\n"
             "  player demo NEW_DIR --encoder ENCODER --model DECODER "
             "[--seconds S]\n  player live --model DIRECTORY < v2-carrier.wav "
             "> stereo.pcm\n"
             "  fingerbot dry-run record|play|stop|rewind "
             "delayed|duplicate|lost|late\n"
             "  trial prepare|analyze WAV [--expected ARCHIVED_PAYLOAD]\n";
      return args.empty() ? 2 : 0;
    }
    int version = 1;
    bool fec = true, recover = false;
    Path report_path, expected_path;
    std::vector<std::string> positional;
    for (size_t idx = 0; idx < args.size(); idx++) {
      auto arg = args[idx];
      if (arg == "--format") {
        require(++idx < args.size() && (args[idx] == "v1" || args[idx] == "v2"),
                "expected v1 or v2");
        version = args[idx] == "v2" ? 2 : 1;
      } else if (arg == "--expected") {
        require(++idx < args.size(), "missing reference path");
        expected_path = args[idx];
      } else if (arg == "--no-fec")
        fec = false;
      else if (arg == "--recover")
        recover = true;
      else if (arg == "--report") {
        require(++idx < args.size(), "missing report path");
        report_path = args[idx];
      } else
        positional.push_back(arg);
    }
    auto &cmd = positional;
    if (!report_path.empty())
      require(!std::filesystem::exists(report_path), "report already exists");
    Json result;
    int status = 0;
    if (cmd.size() == 3 && cmd[0] == "trial" && cmd[1] == "analyze") {
      Wave input(cmd[2]);
      result = analyze(input.signal, expected_path.empty()
                                         ? fixture()
                                         : load(expected_path, 4097));
      status = result["verdict"] == "fail" ? 1 : 0;
    } else if ((cmd.size() == 3 && cmd[0] == "trial" && cmd[1] == "prepare") ||
               (cmd.size() == 2 &&
                (cmd[0] == "demo" || cmd[0] == "calibrate")) ||
               (cmd.size() == 3 && cmd[0] == "encode")) {
      Output output(cmd.back());
      Writer writer(output);
      if (cmd[0] == "trial")
        prepare(writer,
                expected_path.empty() ? fixture() : load(expected_path, 4097));
      else if (cmd[0] == "calibrate")
        calibration(writer);
      else {
        Bytes payload;
        if (cmd[0] == "demo") {
          for (int idx = 0; idx < 4097; idx++)
            payload.push_back(idx * 73 + (idx / 251) * 19 + 90);
        } else
          payload = load(cmd[1], limit);
        encode(writer, payload, version, fec);
        result["payload_bytes"] = payload.size();
      }
      writer.finish();
      result["audio_frames"] = writer.frames;
    } else if (cmd.size() == 3 && cmd[0] == "decode") {
      Wave input(cmd[1]);
      auto decoded = decode(input.signal, version, recover);
      Output output(cmd[2]);
      output.write(decoded.bytes.data(), decoded.bytes.size());
      output.commit();
      result = decoded.report;
    } else if (cmd.size() == 2 && cmd[0] == "scan") {
      Wave input(cmd[1]);
      result = scan(input.signal);
    } else
      throw Error("unknown command or invalid arguments; use --help");
    auto text = result.dump(2) + "\n";
    if (!report_path.empty()) {
      Output report(report_path);
      report.write(text.data(), text.size());
      report.commit();
    }
    std::cout << text;
    return status;
  } catch (const std::exception &error) {
    std::cerr << "encodaurex: " << error.what() << '\n';
    return 2;
  }
}
