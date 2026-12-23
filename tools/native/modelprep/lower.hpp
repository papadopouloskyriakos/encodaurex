#pragma once
#include "model.hpp"
#include <onnx/onnx_pb.h>
namespace ea::model {
onnx::ModelProto static_model(const Bytes &data);
Json lower(int argc, char **argv);
} // namespace ea::model
