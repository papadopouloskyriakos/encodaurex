#include <linux/clk.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/of.h>
#include <linux/platform_device.h>
#include <sound/pcm_params.h>
#include <sound/soc.h>

#include <snd_sunxi_common.h>

struct ea_card {
	struct snd_soc_card card;
	struct snd_soc_dai_link link;
	struct snd_soc_dai_link_component cpu, codec, platform;
	struct mutex clock_lock;
	struct snd_sunxi_dai_ucfmt wire_format;
	unsigned int configured;
};

static int ea_set_serial_delay(struct snd_soc_dai *cpu)
{
	struct snd_soc_card *card = cpu->component->card;
	struct ea_card *state = snd_soc_card_get_drvdata(card);

	return snd_sunxi_extparam_set_state_sync(card->name, EXTPARAM_ID_DAI_UCFMT,
						 &state->wire_format);
}

#include "clock-policy.h"

static void ea_remove_extparams(void *data)
{
	struct ea_card *state = data;

	snd_sunxi_extparam_remove(state->card.name, EXTPARAM_ID_DAI_UCFMT);
	snd_sunxi_extparam_remove(state->card.name, EXTPARAM_ID_HDMI_FMT);
}

static int ea_startup(struct snd_pcm_substream *stream)
{
	struct snd_pcm_runtime *runtime = stream->runtime;
	int ret;

	ret = snd_pcm_hw_constraint_single(runtime, SNDRV_PCM_HW_PARAM_RATE, EA_RATE);
	if (ret < 0)
		return ret;
	ret = snd_pcm_hw_constraint_single(runtime, SNDRV_PCM_HW_PARAM_CHANNELS, EA_CHANNELS);
	if (ret < 0)
		return ret;
	return snd_pcm_hw_constraint_mask64(runtime, SNDRV_PCM_HW_PARAM_FORMAT,
					    SNDRV_PCM_FMTBIT_S32_LE);
}

static int ea_params(struct snd_pcm_substream *stream, struct snd_pcm_hw_params *params)
{
	struct snd_soc_pcm_runtime *runtime = asoc_substream_to_rtd(stream);
	struct ea_card *state = snd_soc_card_get_drvdata(runtime->card);
	int ret;

	mutex_lock(&state->clock_lock);
	ret = ea_clock_start(&state->configured, stream->stream, params_rate(params),
			     params_channels(params), params_format(params),
			     asoc_rtd_to_cpu(runtime, 0), asoc_rtd_to_codec(runtime, 0));
	mutex_unlock(&state->clock_lock);
	return ret;
}

static int ea_free(struct snd_pcm_substream *stream)
{
	struct snd_soc_pcm_runtime *runtime = asoc_substream_to_rtd(stream);
	struct ea_card *state = snd_soc_card_get_drvdata(runtime->card);

	mutex_lock(&state->clock_lock);
	ea_clock_free(&state->configured, stream->stream);
	mutex_unlock(&state->clock_lock);
	return 0;
}

static const struct snd_soc_ops ea_ops = {
	.startup = ea_startup,
	.hw_params = ea_params,
	.hw_free = ea_free,
};

static const struct snd_soc_dapm_widget ea_widgets[] = {
	SND_SOC_DAPM_LINE("Line In", NULL),
	SND_SOC_DAPM_HP("Headphone Out", NULL),
};

static const struct snd_soc_dapm_route ea_routes[] = {
	{ "LINPUT3", NULL, "Line In" },
	{ "RINPUT3", NULL, "Line In" },
	{ "Headphone Out", NULL, "HP_L" },
	{ "Headphone Out", NULL, "HP_R" },
};

static void ea_put_node(void *node)
{
	of_node_put(node);
}

static int ea_get_endpoint(struct device *dev, const char *property,
			   struct snd_soc_dai_link_component *endpoint)
{
	struct device_node *node = of_parse_phandle(dev->of_node, property, 0);

	if (!of_device_is_available(node)) {
		of_node_put(node);
		return -EINVAL;
	}
	endpoint->of_node = node;
	return devm_add_action_or_reset(dev, ea_put_node, node);
}

static int ea_probe(struct platform_device *pdev)
{
	struct device *dev = &pdev->dev;
	struct ea_card *state;
	struct clk *clock;
	unsigned long rate;
	int ret;

	if (!of_machine_is_compatible("radxa,cubie-a7z"))
		return -ENODEV;
	state = devm_kzalloc(dev, sizeof(*state), GFP_KERNEL);
	if (!state)
		return -ENOMEM;
	ret = ea_get_endpoint(dev, "encodaurex,cpu", &state->cpu);
	if (ret)
		return ret;
	ret = ea_get_endpoint(dev, "encodaurex,codec", &state->codec);
	if (ret)
		return ret;
	if (!of_device_is_compatible(state->codec.of_node, "wlf,wm8960") ||
	    !of_device_is_compatible(state->cpu.of_node, "allwinner,sunxi-snd-plat-i2s"))
		return -EINVAL;
	clock = of_clk_get_by_name(state->codec.of_node, "mclk");
	if (IS_ERR(clock))
		return PTR_ERR(clock);
	rate = clk_get_rate(clock);
	clk_put(clock);
	if (rate != EA_MCLK)
		return -EINVAL;
	state->codec.dai_name = "wm8960-hifi";
	state->platform.of_node = state->cpu.of_node;
	state->link.name = "ULTRA V3 I2S0";
	state->link.stream_name = "ULTRA V3 stereo";
	state->link.cpus = &state->cpu;
	state->link.num_cpus = 1;
	state->link.codecs = &state->codec;
	state->link.num_codecs = 1;
	state->link.platforms = &state->platform;
	state->link.num_platforms = 1;
	state->link.ops = &ea_ops;
	state->link.symmetric_rate = 1;
	state->link.symmetric_channels = 1;
	state->link.symmetric_sample_bits = 1;
	state->card.dev = dev;
	state->card.owner = THIS_MODULE;
	state->card.name = "EncodAurex ULTRA V3";
	state->card.dai_link = &state->link;
	state->card.num_links = 1;
	state->card.dapm_widgets = ea_widgets;
	state->card.num_dapm_widgets = ARRAY_SIZE(ea_widgets);
	state->card.dapm_routes = ea_routes;
	state->card.num_dapm_routes = ARRAY_SIZE(ea_routes);
	mutex_init(&state->clock_lock);
	state->wire_format.fmt = SND_SOC_DAIFMT_I2S;
	state->wire_format.data_late = 1;
	snd_soc_card_set_drvdata(&state->card, state);
	ret = devm_add_action_or_reset(dev, ea_remove_extparams, state);
	if (ret)
		return ret;
	return devm_snd_soc_register_card(dev, &state->card);
}

static const struct of_device_id ea_match[] = {
	{ .compatible = "encodaurex,ultra-v3-24m-lab" },
	{}
};
MODULE_DEVICE_TABLE(of, ea_match);

static struct platform_driver ea_driver = {
	.driver = {
		.name = "ea-ultra-v3",
		.of_match_table = ea_match,
	},
	.probe = ea_probe,
};
module_platform_driver(ea_driver);
MODULE_DESCRIPTION("EncodAurex ULTRA V3 48 kHz stereo on the Cubie A7Z");
MODULE_LICENSE("GPL");
