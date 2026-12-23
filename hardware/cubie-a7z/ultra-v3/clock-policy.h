#define EA_RATE 48000U
#define EA_CHANNELS 2U
#define EA_WIDTH 32U
#define EA_MCLK 24000000U
#define EA_SYSCLK (EA_RATE * 256U)
#define EA_CPU_PLL (EA_RATE * 512U)
#define EA_BCLK (EA_RATE * EA_CHANNELS * EA_WIDTH)

static int ea_clock_start(unsigned int *configured, int stream,
			  unsigned int rate, unsigned int channels, int format,
			  struct snd_soc_dai *cpu, struct snd_soc_dai *codec)
{
	unsigned int mode = SND_SOC_DAIFMT_I2S | SND_SOC_DAIFMT_NB_NF |
			    SND_SOC_DAIFMT_CBS_CFS;
	int ret;

	if ((stream != SNDRV_PCM_STREAM_PLAYBACK && stream != SNDRV_PCM_STREAM_CAPTURE) ||
	    rate != EA_RATE || channels != EA_CHANNELS || format != SNDRV_PCM_FORMAT_S32_LE)
		return -EINVAL;
	if (!*configured) {
		ret = ea_set_serial_delay(cpu);
		if (ret < 0)
			return ret;
		ret = snd_soc_dai_set_pll(cpu, 0, 0, EA_CPU_PLL, EA_CPU_PLL);
		if (ret < 0)
			return ret;
		ret = snd_soc_dai_set_sysclk(cpu, 0, 0, SND_SOC_CLOCK_OUT);
		if (ret < 0)
			return ret;
		ret = snd_soc_dai_set_bclk_ratio(cpu, EA_CPU_PLL / EA_BCLK);
		if (ret < 0)
			return ret;
		ret = snd_soc_dai_set_fmt(cpu, mode);
		if (ret < 0)
			return ret;
		ret = snd_soc_dai_set_tdm_slot(cpu, 0, 0, EA_CHANNELS, EA_WIDTH);
		if (ret < 0)
			return ret;
		ret = snd_soc_dai_set_pll(codec, 0, 0, EA_MCLK, 0);
		if (ret < 0)
			return ret;
		ret = snd_soc_dai_set_sysclk(codec, 0, EA_SYSCLK, SND_SOC_CLOCK_IN);
		if (ret < 0)
			return ret;
		ret = snd_soc_dai_set_fmt(codec, mode);
		if (ret < 0)
			return ret;
	}
	*configured |= 1U << stream;
	return 0;
}

static void ea_clock_free(unsigned int *configured, int stream)
{
	if (stream == SNDRV_PCM_STREAM_PLAYBACK || stream == SNDRV_PCM_STREAM_CAPTURE)
		*configured &= ~(1U << stream);
}
